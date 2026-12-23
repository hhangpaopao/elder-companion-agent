"""三页面后端编排（老人页 / 后台页 / 家属页）——与 HTTP 框架无关。

分工（方案 §2.3 身份信任根）：
- `server.py` 只做 HTTP：路由、静态文件、从 `Authorization: Bearer` 读 token 并验签；
- 本模块只接收**已验签的 claim 字典**，不解析 token、不读 URL 里传的 role；
- 页面可见范围由 `views.py` 的代码判定，这里只负责组装数据与调用 Agent 链路。

数据来源（不含糊）：
- mock 模式：全部在内存（MockStorage + 内存信号/报告表），进程重启即丢，只给测试与演示用；
- real 模式：对话原文与信号落 MySQL，启动时从库读回（A-01/A-02）；库空才用内置演示数据，
  且页面横幅会写明当前是"库里的真数据"还是"内置演示数据"；
- 报告仍在内存（Python 只算内容，状态与审批待 Java 落库）。
- 两路召回是 `DemoSearch` / `DemoVector` 的**内存子串匹配替身**，不是 ES BM25 / Qdrant；
  RRF 融合、权限前置/复核、rerank 开关、出处闸仍是 `retrieval.py` 的真代码真跑，
  **召回效果不主张**（无金标，与方案 §7 C 档一致）；
- 模型回复是占位文本（千问未接），页面顶部有显式横幅，不假装是模型输出。
"""

import threading
import time
import uuid
import logging
import warnings
from dataclasses import asdict
from datetime import datetime
from types import SimpleNamespace

import elder_agent.adapters.adapters as adapters
import data.seed as seed
import elder_agent.processor.report.views as views
from elder_agent.adapters.langfuse_sink import build_sink
from elder_agent.care.candidates import build_candidates
from elder_agent.core.config import Config
from elder_agent.core.load_prompt import load_prompt
from elder_agent.memory.daily import build_daily_report, content_summary
from elder_agent.memory.candidate import candidate_to_memory, extract_candidates
from elder_agent.memory.distill import already_distilled, distill_day, distill_id
from elder_agent.memory.proactive import DAILY_MAX, WINDOW_END_HOUR, WINDOW_START_HOUR
from elder_agent.memory.proactive import plan as proactive_plan_decision
from elder_agent.security.audit import pairing_summary
from elder_agent.security.output_guard import redact
from elder_agent.utils.quality_eval import QualityWorkbench, QUALITY_LOG, extract_samples
from elder_agent.security.events import EventSink, new_call_id
from elder_agent.security.identity import Claim, TokenError, check_in_gate, require_role
from elder_agent.processor.chat.loop import CATEGORY_LABELS, ConversationLoop, match_danger
from elder_agent.processor.chat.semantic_cache import SemanticCache
from elder_agent.schema.models import Memory, Signal, Turn
from elder_agent.processor.report.report import approve, draft_report, reject, submit_for_review
from elder_agent.processor.retrieval.retrieval import HybridRetriever
from elder_agent.memory.signals import Extracted, extract_signals, verify_anchors

log = logging.getLogger("elder_agent.service")


REVIEWER_CLAIM = {"elder_id": "R001", "role": "reviewer", "checkin_status": "在住"}
# 文案移到 prompts/*.md（改措辞不用动代码），常量名保留兼容 import。
DEMO_LLM_REPLY = load_prompt("demo_reply").rstrip("\n")
DEMO_BANNER = load_prompt("banner").rstrip("\n")


def _now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _grams(text):
    """2-gram 集合，用于演示检索的打分（不是分词，也不代表语义）。"""
    s = "".join(ch for ch in (text or "") if not ch.isspace())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _overlap(query, text):
    return len(_grams(query) & _grams(text))


class DemoLLM(adapters.LLMAdapter):
    """千问未接入时的占位模型：只回一句**明确标注**的占位文本，不冒充模型输出。"""

    def generate(self, prompt, model=None):
        return DEMO_LLM_REPLY


class DemoEmbedding(adapters.EmbeddingAdapter):
    """embedding:8081 的替身：不产出语义向量，只把文本传给 DemoVector。效果不主张。"""

    def __init__(self):
        self.last_text = ""

    def embed(self, text):
        self.last_text = text or ""
        return [float(len(self.last_text) % 97), 1.0]


class DemoSearch(adapters.SearchAdapter):
    """ES BM25 的替身：内存 2-gram 重叠打分（含正文+锚点）。**不是 ES，效果不主张**。"""

    def __init__(self, recall):
        self._recall = recall

    def keyword_search(self, query, top_k=20, elder_ids=None):
        return self._recall(query, top_k, elder_ids, "all")


class DemoVector(adapters.VectorAdapter):
    """Qdrant 的替身：同一批记忆、只按正文打分并倒序，用于制造两路名次差异。"""

    def __init__(self, recall, embedding):
        self._recall = recall
        self._embedding = embedding
        self.deleted = set()        # A-12：记录删除动作，便于测试断言"确实调了删除"

    def vector_search(self, vector, top_k=20, elder_ids=None):
        return self._recall(self._embedding.last_text, top_k, elder_ids, "content")

    def delete_point(self, memory_id):
        self.deleted.add(memory_id)
        return True


class DemoService:
    """演示态服务：一份内存数据 + 三页面 API + 老人对话入口。

    所有方法第一个参数都是**已验签的 claim 字典**；角色只从 claim 取（§2.3）。
    """

    def __init__(self, cfg=None, storage=None, quality_persist_path=None):
        # 默认 mock（测试无参构造不受真实 .env 影响）；服务入口显式注入 load_config() 走 real。
        # storage 可注入：测试用它模拟"重启后接同一份库"，不额外造假连接。
        self.cfg = cfg if cfg is not None else Config({})
        real = self.cfg.mode == "real"

        if real:
            # real 模式：全套真适配器（构造只读配置、不联网；连接失败在调用时明确抛错，
            # 不静默降级成 mock —— 反方第③条）。检索失败 loop 记 retrieval_error 不阻塞对话。
            self.storage = storage or adapters.get_adapter("storage", self.cfg)
            self.embedding = adapters.get_adapter("embedding", self.cfg)
            search = adapters.get_adapter("search", self.cfg)
            vector = adapters.get_adapter("vector", self.cfg)
            llm = adapters.get_adapter("llm", self.cfg)
            self.retriever = HybridRetriever(
                search, vector, self.embedding, storage=self.storage, top_k=3,
            )
        else:
            # mock 模式：内存替身，173 测试与演示页面不受影响
            self.storage = storage or adapters.MockStorage()
            self.embedding = DemoEmbedding()
            llm = DemoLLM()
            vector = DemoVector(self._recall, self.embedding)
            self.retriever = HybridRetriever(
                DemoSearch(self._recall), vector,
                self.embedding, top_k=3,
            )
        # A-12 删除时要用：Qdrant 侧真删点，MySQL 侧只关窗
        self.vector = vector
        self.loop = ConversationLoop(
            cfg=self.cfg, storage=self.storage, llm=llm, retriever=self.retriever,
            # A-04 并发隔离：每轮新建 sink，请求之间不共享事件池（原实现共用一个
            # sink 并在 run 开头 clear，两个请求并发时必然清掉对方的事件）。
            sink_factory=build_sink if real else EventSink,
            # A-17 缓存只在 real 模式开：mock 下不开，避免测试里同句命中缓存后
            # 事件条数变化，让"某轮到底调没调模型"变得不可断言。
            cache=self._build_cache(real),
        )
        # 同一老人的写操作串行（附录 A-04）：不同老人可并行，同一人不能交错写
        self._elder_locks = {}
        self._locks_guard = threading.Lock()
        # 容器先留空，由 _bootstrap 决定填真库数据还是内置演示数据
        self.elders = {}
        self.memories = []
        self.signals = {}
        self.messages = {}
        self.reports = []
        # 陪伴质量人工评测台：默认内存态（测试可复现）；服务启动时显式给
        # QUALITY_LOG 才落本地 JSONL，重启可回放，不依赖云库。
        self.quality = QualityWorkbench(persist_path=quality_persist_path)
        self.turn_counts = {}
        self.data_source = "seed"      # seed / storage：页面横幅按它如实标注
        self.hydrate_error = ""        # 启动读库失败的原因（非空时页面必须写明）
        self._sig_seq = 0
        self._bootstrap()

    def llm_label(self):
        """health 用：如实标注当前挂的是真模型还是占位。"""
        return ("qwen（%s）" % self.loop.llm.model) if self.cfg.mode == "real" \
            else "placeholder（千问未接入）"

    def _build_cache(self, real):
        """A-17：只有 real 模式且开关未关才建缓存；mock 下一律 None（关闭）。"""
        if not real:
            return None
        if str(self.cfg.get("SEMANTIC_CACHE", "1")).strip().lower() in ("0", "false", "off", "no"):
            return None
        return SemanticCache()

    def banner(self):
        """页面横幅：按**实际数据来源**标注，不夸大也不自贬。

        三种状态必须能分开：库里的真数据 / 库空用演示数据 / 读库失败退回演示数据。
        最后一种最容易被写成"正常"，那样核查人会把演示数据当真实记录看。
        """
        if self.cfg.mode != "real":
            return DEMO_BANNER
        if self.hydrate_error:
            return ("真云模式：启动时读库失败（%s），当前页面是内置演示数据，不是真实记录。"
                    % self.hydrate_error[:80])
        if self.data_source == "storage":
            return ("真云模式：对话与信号来自 MySQL，检索走 ES/Qdrant，模型为千问"
                    "（连通性以 health_check 为准）。")
        return "真云模式：库中暂无对话与信号，页面为内置演示数据；聊一句即会写入库。"

    # ---------- 数据装载：先读库，库空才用内置演示数据 ----------

    def _bootstrap(self):
        if self._hydrate_from_storage():
            self.data_source = "storage"
            return
        self.data_source = "seed"
        self._seed_demo_data()

    def _hydrate_from_storage(self):
        """从库读回名册/对话/信号；库空或读取失败都返回 False，由调用方退回演示数据。

        两种 False 必须分开记：读取失败写进 `hydrate_error` 并在横幅里显示原因，
        不能当成"库里没数据"悄悄展示演示数据（反方第③条：不静默降级）。
        名册允许用内置名单兜底——现在没有注册流程，老人名单是系统内置的，不是演示内容。
        """
        try:
            elders = list(self.storage.list_elders())
        except Exception as exc:
            self.hydrate_error = "%s: %s" % (type(exc).__name__, exc)
            log.warning("启动读库失败，退回内置演示数据：%s" % self.hydrate_error)
            return False

        self.elders = {e.elder_id: e for e in (elders or list(seed.ELDERS))}
        self.signals = {eid: [] for eid in self.elders}
        self.messages = {eid: [] for eid in self.elders}
        self.turn_counts = {eid: 0 for eid in self.elders}

        total_turns = 0
        total_signals = 0
        try:
            for eid in self.elders:
                for t in self.storage.list_turns(eid):
                    self.messages[eid].append({
                        "role": t.role, "elder_id": eid,
                        "text": t.text, "time": t.created_at,
                    })
                    if t.role == "elder":
                        self.turn_counts[eid] += 1
                    total_turns += 1
                sigs = list(self.storage.list_signals(eid))
                self.signals[eid] = sigs
                total_signals += len(sigs)
        except Exception as exc:
            # 读了一半失败：清干净再退回，避免"半真半演示"的混合状态
            self.hydrate_error = "%s: %s" % (type(exc).__name__, exc)
            log.warning("启动读库中途失败，退回内置演示数据：%s" % self.hydrate_error)
            self.elders, self.signals, self.messages, self.turn_counts = {}, {}, {}, {}
            return False

        # 新信号序号接着已加载的走，避免与库里已有的重名
        self._sig_seq = total_signals
        return total_turns > 0 or total_signals > 0

    def _seed_demo_data(self):
        # 容器一律重建：hydrate 中途失败时可能已经被改脏，不能假设还是初值
        self.elders = {e.elder_id: e for e in seed.ELDERS}
        self.signals = {eid: [] for eid in self.elders}
        self.messages = {eid: [] for eid in self.elders}
        self.turn_counts = {eid: 0 for eid in self.elders}
        self._sig_seq = 0
        self.memories = seed.build_memories()
        for s in seed.build_signals():
            self.signals[s.elder_id].append(s)
        # 历史对话：让老人页一进来不是空白；明确是 seed 演示数据
        for eid, utts in seed.UTTERANCES.items():
            for text in utts:
                self.messages[eid].append({"role": "elder", "elder_id": eid,
                                           "text": text, "time": "2026-11-28T10:00:00"})
                self.messages[eid].append({"role": "agent", "elder_id": eid,
                                           "text": "嗯，我记着呢。（历史演示数据）",
                                           "time": "2026-11-28T10:00:05"})
        # 一份已审核发布的报告，给家属页一个有内容的样例（E002/E003 保持"生成中"）
        for s in self.signals["E001"]:
            s.confirmed = True
        rpt = draft_report("R-SEED-001", "E001", "2026-11-22 ~ 2026-11-28",
                           self.signals["E001"], "2026-11-28T21:00:00")
        submit_for_review(rpt, REVIEWER_CLAIM, "2026-11-28T21:05:00")
        approve(rpt, REVIEWER_CLAIM, "2026-11-28T21:10:00", note="seed 演示数据")
        self.reports.append(rpt)

    # ---------- 演示检索（替身，标注清楚） ----------

    def _recall(self, query, top_k, elder_ids, field):
        if not query:
            return []
        allowed = set(elder_ids or [])
        scored = []
        for m in self.memories:
            if allowed and m.elder_id not in allowed:
                continue
            if not m.current:
                # A-12：删除/关窗的记忆不参与召回。真实链路靠 ES/Qdrant 的
                # current=true 下推过滤，这里让演示链路与之一致。
                continue
            text = (m.content + " " + m.source_anchor) if field == "all" else m.content
            score = _overlap(query, text)
            if score <= 0:
                continue
            scored.append((score, m))
        if field == "content":
            scored.sort(key=lambda kv: (kv[0], kv[1].memory_id), reverse=True)
        else:
            scored.sort(key=lambda kv: (-kv[0], kv[1].memory_id))
        return [self._payload(m) for _, m in scored[:top_k]]

    @staticmethod
    def _payload(memory):
        return {
            "memory_id": memory.memory_id, "elder_id": memory.elder_id,
            "layer": memory.layer, "content": memory.content,
            "source_anchor": memory.source_anchor, "source_time": memory.source_time,
            "current": memory.current,
        }

    # ---------- 身份/角色 ----------

    def me(self, claims):
        claim = Claim.from_mapping(claims)
        return {"elder_id": claim.elder_id, "role": claim.role,
                "checkin_status": claim.checkin_status, "exp": claim.exp,
                "in_residence": check_in_gate(claim)}

    def elders(self, claims):
        require_role(Claim.from_mapping(claims), ("elder", "reviewer", "family"))
        return [{"elder_id": e.elder_id, "name": e.name,
                 "checkin_status": e.checkin_status} for e in self.elders.values()]

    # ---------- 老人页 ----------

    def elder_page(self, claims, elder_id):
        claim = Claim.from_mapping(claims)
        require_role(claim, ("elder",))
        res = views.elder_chat_view(claim, elder_id, self.messages.get(elder_id, []))
        if res.status != "ok":
            return {"status": res.status, "reason": res.reason, "banner": self.banner()}
        elder = self.elders.get(elder_id)
        return {
            "status": "ok", "elder_id": elder_id,
            "name": elder.name if elder else elder_id,
            "checkin_status": elder.checkin_status if elder else "",
            "messages": res.data["messages"],
            "banner": self.banner(),
        }

    def elder_send(self, claims, text, session_id=None):
        """老人说一句：真跑 Loop（在住闸/越权闸/危险升级/按需检索/埋点/checkpoint）。

        session_id 由 Java 每轮生成并透传（便于跨服务用同一个 id 串日志/事件/对话）；
        不传时沿用内部生成，保证直接调 Python 的老路径照常工作。
        **每条消息必须唯一**——checkpoint 按它幂等去重，重复 id 会拿回旧回复。
        """
        claim = Claim.from_mapping(claims)
        require_role(claim, ("elder",))
        target = claim.elder_id
        text = (text or "").strip()
        if not text:
            raise ValueError("消息为空")
        if len(text) > 2000:
            raise ValueError("消息过长（上限 2000 字）")

        # 同一老人的整轮串行：Loop 写 checkpoint / 消息追加 / 信号抽取三者必须原子，
        # 否则并发下 turn_counts 会丢增量、信号会跟错轮次。不同老人仍可并行。
        with self._lock_for(target):
            # 每条唯一：同一 id 重放会被 checkpoint 幂等跳过、拿回旧回复。
            # Java 透传的 id 优先；没传（直连 Python / 老客户端）才自己生成。
            if not session_id:
                session_id = "sess-%s-%s" % (target, uuid.uuid4().hex[:12])
            res = self.loop.run(claims, text, session_id, target_elder_id=target, now=None)

            if res.status in ("ok", "escalated"):
                now = _now_iso()
                self.messages[target].append(
                    {"role": "elder", "elder_id": target, "text": text, "time": now})
                if res.reply:
                    self.messages[target].append(
                        {"role": "agent", "elder_id": target, "text": res.reply, "time": now})
                self.turn_counts[target] = self.turn_counts.get(target, 0) + 1
                self._persist_turns(session_id, target, text, res.reply, now)
                extracted = self._extract(text, now, target)
                self._extract_candidates(text, now, target)
            else:
                extracted = []

        return {
            "status": res.status, "reason": res.reason, "reply": res.reply,
            "alert_id": res.alert_id,
            "budget_exceeded": res.budget_exceeded,
            "output_blocked": res.output_blocked,
            "danger_category": res.danger_category,
            "route_tier": res.route_tier,
            "route_reason": res.route_reason,
            "cache_hit": res.cache_hit,
            "retrieval_steps": res.retrieval_steps,
            "retrieval_context": res.retrieval_context,
            "retrieval_error": res.retrieval_error,
            "signals": [self._signal_dict(e.signal) for e in extracted],
            "anchors_ok": verify_anchors(extracted),
            "banner": self.banner(),
        }

    def _persist_turns(self, session_id, elder_id, text, reply, now):
        """对话原文落库（A-01）。

        失败只告警、不打断本轮：老人已经拿到回复，落库是副作用；若在这里抛错，
        等于因为"存审计"让老人收不到话。失败必须留痕（warning），页面横幅不需要改，
        因为下一轮仍会继续写。
        """
        turns = []
        if text:
            turns.append(Turn(elder_id=elder_id, role="elder", text=redact(text),
                              created_at=now, session_id=session_id))
        if reply:
            turns.append(Turn(elder_id=elder_id, role="agent", text=redact(reply),
                              created_at=now, session_id=session_id))
        if not turns:
            return
        try:
            self.storage.save_turns(turns)
        except Exception as exc:
            log.warning("对话原文落库失败（不打断对话）：%s: %s"
                          % (type(exc).__name__, exc))

    def _extract(self, text, time_iso, elder_id):
        """代码规则抽信号（不诊断不打分），抽到即落库。

        危险话术单独归到"危险话术"类：不能把"活着没什么意思"记成"心情倾向"——
        类型错了，核查人第一眼就会低估严重性；没抽到任何信号时也要留一条危险记录。
        """
        self._sig_seq += 1
        batch = uuid.uuid4().hex[:6]      # 每批一个前缀：进程重启后序号归零也不会撞主键
        extracted = extract_signals(text, time_iso, elder_id, signal_seq=self._sig_seq)
        category, hit, _advice = match_danger(text)
        if category:
            label = CATEGORY_LABELS[category]
            if not extracted:
                sig = Signal(
                    signal_id="", elder_id=elder_id,
                    signal_type="危险话术",
                    content="出现%s表达，已升级核查人" % label,
                    source_anchor=hit, source_time=time_iso,
                )
                extracted = [Extracted(sig, text)]
            else:
                for e in extracted:
                    e.signal.signal_type = "危险话术"
                    e.signal.content = "出现%s表达，已升级核查人" % label
        # 一句话可能同时命中多个信号：逐个编号。原实现给整批同一个 id，
        # 落库时后一条会覆盖前一条（主键冲突），核查人只能看到一条。
        for i, e in enumerate(extracted, 1):
            e.signal.signal_id = "%s-%s-%d" % (elder_id, batch, i)
            self.signals[elder_id].append(e.signal)
            try:
                self.storage.save_signal(e.signal)
            except Exception as exc:
                log.warning("信号落库失败（不打断对话）：%s: %s"
                              % (type(exc).__name__, exc))
        return extracted

    # ---------- 主动关怀（A-10） ----------

    def proactive_plan(self, claims, elder_id=None, now_iso=None, force=False):
        """算一次"该不该发"，并把决策落成 event（幂等依据）。

        force 仅供测试按钮：跳过业务判据、记 proactive.test 而非 proactive.sent，
        这样反复点测试不会污染真实的每日额度与间隔判据。

        记录先说清两件事：
        1. **先记 sent 再让 Java 投递**：万一投递失败，结果是"少打扰一次"；
           反过来（投递成功但没记）会重复打扰。两害相权，宁可漏。
        2. 记不下 sent 就**不发**（异常向上抛，Java 收到 5xx 不会投递）——
           没有幂等依据的发送等于埋一个必然重复的坑。
        """
        claim = Claim.from_mapping(claims)
        require_role(claim, ("reviewer",))
        target = elder_id or claim.elder_id
        now = now_iso or _now_iso()
        day = now[:10]

        # 启动读库失败时不能硬判：「老人最近说过话没有」靠 messages，而 messages 是
        # 启动时从库里 hydrate 的。hydrate 失败还照发，等于在"不知道老人刚说过什么"
        # 的情况下打扰他。这里选择不发，并把 degraded 原因原样返回，让调用方看见
        # （不是静默当成"没发过"）。
        if self.hydrate_error:
            self._record_proactive_decision(
                target, now, "storage_degraded",
                {"sent": "unknown", "last_turn": "unknown",
                 "forced": bool(force), "degraded": "yes"})
            return {
                "status": "ok", "elder_id": target, "now": now,
                "should_send": False, "reason": "storage_degraded",
                "text": "", "recorded": "",
                "sent_today": None,      # 不知道就报 None，不报 0
                "daily_max": DAILY_MAX,
                "window": "%02d:00-%02d:00" % (WINDOW_START_HOUR, WINDOW_END_HOUR),
                "degraded": self.hydrate_error,
            }

        events = self.storage.list_events_by_day(day, elder_id=target)
        sent_times = [e.created_at for e in events
                      if e.kind == "proactive.sent" and e.created_at]
        missed_recorded = any(e.kind == "proactive.missed" for e in events)

        last_turn = ""
        for msg in reversed(self.messages.get(target, [])):
            if msg.get("role") == "elder":
                last_turn = msg.get("time", "")
                break

        decision = proactive_plan_decision(
            now, sent_times, last_turn or None, missed_recorded,
            anchor=self._anchor_for(target), force=bool(force),
        )
        # 决策日志先写：即便后续 sent 记录失败并抛错，也能查到"当时为什么判该发"。
        self._record_proactive_decision(
            target, now, decision.reason,
            {"sent": len(sent_times), "missed": bool(missed_recorded),
             "last_turn": last_turn or "none", "forced": bool(force)})
        recorded = ""
        if decision.record_kind:
            self._record_proactive(target, decision, now)
            recorded = decision.record_kind

        # 测试发送（proactive.test）不计入当日额度：它不是真实投递，不能占名额。
        sent_today = len(sent_times) + (1 if recorded == "proactive.sent" else 0)
        return {
            "status": "ok", "elder_id": target, "now": now,
            "should_send": decision.should_send,
            "reason": decision.reason,
            "text": decision.text if decision.should_send else "",
            "recorded": recorded,
            "forced": bool(force),
            "sent_today": sent_today,
            "daily_max": DAILY_MAX,
            "window": "%02d:00-%02d:00" % (WINDOW_START_HOUR, WINDOW_END_HOUR),
        }

    def _record_proactive_decision(self, elder_id, now_iso, reason, snapshot):
        """每次规划都留一条决策依据；失败只 warning，不阻断关怀主流程。

        只记判定所需的事实（次数/时间窗/最近发言时刻/force），不记文案和原话——
        工具级日志的纪律在这里同样成立。
        """
        call_id = new_call_id("proactive-decision")
        bits = " ".join("%s=%s" % (k, v) for k, v in snapshot.items())
        detail = "proactive.decision | reason=%s %s" % (reason, bits)
        sink = EventSink()
        sink.emit(
            event_id="%s-decision" % call_id,
            tool_call_id=call_id,
            session_id="proactive-%s-%s" % (elder_id, now_iso[:10]),
            elder_id=elder_id, kind="proactive.decision", detail=detail,
            created_at=now_iso,
        )
        try:
            self.storage.save_events(list(sink.events))
        except Exception as exc:
            log.warning("主动关怀决策日志写入失败（不影响判定）：%s: %s"
                        % (type(exc).__name__, exc))

    def _anchor_for(self, elder_id):
        """主动关怀的锚点：只取**已确认**信号的原文锚点，没有就不带话题。"""
        confirmed = [s for s in self.signals.get(elder_id, [])
                     if s.confirmed and s.source_anchor]
        return confirmed[-1].source_anchor if confirmed else ""

    def _record_proactive(self, elder_id, decision, now_iso):
        call_id = new_call_id("proactive")
        kind = decision.record_kind
        detail = "%s | reason=%s" % (kind, decision.reason)
        # 真实发送与测试发送都要记文案（复核时要知道"当时说了什么"）；两者都要
        # 「记不下就不发」，否则没有幂等依据。
        is_send = kind in ("proactive.sent", "proactive.test")
        if is_send:
            detail += " text=%s" % redact(decision.text)
        sink = EventSink()
        sink.emit(
            event_id="%s-%s" % (call_id, kind.rsplit(".", 1)[-1]),
            tool_call_id=call_id,
            session_id="proactive-%s-%s" % (elder_id, now_iso[:10]),
            elder_id=elder_id, kind=kind, detail=detail, created_at=now_iso,
        )
        try:
            self.storage.save_events(list(sink.events))
        except Exception as exc:
            if is_send:
                raise           # 记不下就不发（见 proactive_plan 注释）
            log.warning("主动关怀 missed 记录失败（不影响主流程）：%s: %s"
                          % (type(exc).__name__, exc))

    def proactive_deliver(self, claims, elder_id, text):
        """把主动关怀文案写进老人会话（J-02 的"投递"）。

        为什么单独一个接口、不在 plan 里顺手写：
        plan 是纯决策（而且是"先记 sent 才能保证幂等"的那一半），投递是副作用。
        混在一起后，plan 就不能被单测直接复用，失败时也分不清是"算错了"还是"送不出去"。

        投递只做"进会话 + 落 turn"：不抽信号、不写记忆——一句问候不该变成画像证据。
        """
        claim = Claim.from_mapping(claims)
        require_role(claim, ("reviewer",))
        target = elder_id or claim.elder_id
        text = (text or "").strip()
        if not text:
            raise ValueError("投递内容为空")
        if len(text) > 2000:
            raise ValueError("投递内容过长（上限 2000 字）")

        now = _now_iso()
        session_id = "proactive-%s-%s" % (target, uuid.uuid4().hex[:12])
        with self._lock_for(target):
            self.messages.setdefault(target, []).append(
                {"role": "agent", "elder_id": target, "text": text,
                 "time": now, "source": "proactive"})
            self._persist_turns(session_id, target, "", text, now)
        return {"status": "ok", "elder_id": target, "delivered": True, "at": now}

    def _extract_candidates(self, text, time_iso, elder_id):
        """候选画像落库（A-11）：只进候选表，**不进 memory**，等人确认。"""
        for cand in extract_candidates(text, time_iso, elder_id):
            try:
                self.storage.save_candidate(cand)
            except Exception as exc:
                log.warning("候选画像落库失败（不打断对话）：%s: %s"
                              % (type(exc).__name__, exc))

    # ---------- 后台页（核查人） ----------

    def reviewer_dashboard(self, claims, elder_id, date=None):
        require_role(Claim.from_mapping(claims), ("reviewer",))
        date = date or self._latest_date(elder_id)
        sigs = self.signals.get(elder_id, [])
        utt_map = self._utterance_map(elder_id)
        daily = build_daily_report(
            elder_id, date, sigs, utt_map,
            turn_count=self.turn_counts.get(elder_id, 0),
            memory_calls=0,     # 未接真检索计数；填 0 不编数字
        )
        summary = content_summary(elder_id, date, sigs, utt_map)

        # 只取**当天**的信号：历史信号不能混进"今日信号"，否则核查人看到的是旧事
        todays = [s for s in sigs if (s.source_time or "").startswith(date)]
        # 锚点展开：把 daily.evidence 里的 origin（逐字原文）带到信号上给 views 用
        origin_of = {e["signal_id"]: e["origin"] for e in daily.evidence}
        wrapped = [
            SimpleNamespace(
                signal_id=s.signal_id, signal_type=s.signal_type,
                source_anchor=s.source_anchor, source_time=s.source_time,
                origin=origin_of.get(s.signal_id, ""), confirmed=s.confirmed,
            )
            for s in todays
        ]
        res = views.reviewer_dashboard_view(
            claims, elder_id, daily=asdict(daily), signals=wrapped, summary=summary)
        if res.status != "ok":
            return {"status": res.status, "reason": res.reason}

        data = dict(res.data)
        data["status"] = "ok"
        data["date"] = date
        data["elder"] = self._elder_brief(elder_id)
        data["alerts"] = [asdict(a) for a in
                          self.storage.list_alerts(elder_id, status="pending")]
        data["reports"] = [self._report_dict(r) for r in self.reports
                           if r.elder_id == elder_id]
        data["mood_timeline"] = self._mood_timeline(elder_id)
        data["banner"] = self.banner()
        return data

    def _mood_timeline(self, elder_id, limit=12):
        """最近几轮老人发言的情绪标签（代码按词命中判定，不打分、不产信号、不下诊断）。

        positive/negative/neutral 三档，前端画竖向趋势条用；
        只反映"这句话命中了什么词"，不推断心理状态，也不进 signals（不污染日报计数）。
        """
        from elder_agent.memory.signals import MOOD_NEGATIVE, MOOD_POSITIVE
        msgs = [m for m in self.messages.get(elder_id, []) if m.get("role") == "elder"]
        out = []
        for m in msgs[-limit:]:
            text = m.get("text", "") or ""
            hit_pos = [w for w in MOOD_POSITIVE if w in text]
            hit_neg = [w for w in MOOD_NEGATIVE if w in text]
            mood = ("negative" if hit_neg else "positive" if hit_pos else "neutral")
            out.append({"time": m.get("time", ""), "text": text[:40], "mood": mood})
        return out

    def reviewer_confirm_signal(self, claims, signal_id, confirmed):
        """核查人确认/撤回信号（人工审核动作）。

        与"对话落库"不同：这是人点出来的结论，写库失败必须如实报错、不能假装成功，
        所以内存状态要回滚到写库前的值，保持内存与库一致。
        """
        require_role(Claim.from_mapping(claims), ("reviewer",))
        for sigs in self.signals.values():
            for s in sigs:
                if s.signal_id == signal_id:
                    before = s.confirmed
                    s.confirmed = bool(confirmed)
                    try:
                        self.storage.update_signal_confirmed(signal_id, s.confirmed)
                    except Exception:
                        s.confirmed = before      # 回滚：不留下"内存已改、库里没改"的假象
                        raise
                    return {"status": "ok", "signal_id": signal_id,
                            "confirmed": s.confirmed}
        raise KeyError("信号不存在：%s" % signal_id)

    def care_candidates(self, claims, elder_id, date=None):
        """把当天信号聚成护理任务候选（只读，不落库；落库归 Java 的 care_task）。

        只读接口不写任何状态：GET 必须可重放。判据（哪类信号建任务、危险话术走预警）
        全在 `care/candidates.py`，Java 侧只按 `create_task` 决定落不落库。
        """
        require_role(Claim.from_mapping(claims), ("reviewer",))
        date = date or self._latest_date(elder_id)
        sigs = self.signals.get(elder_id, [])
        candidates = build_candidates(elder_id, sigs, date)
        return {
            "status": "ok",
            "elder_id": elder_id,
            "date": date,
            "candidates": candidates,
            # 没有信号时明确是 0 条，不是"未采集"——信号表是代码算出来的，空就是空
            "count": len(candidates),
        }

    def reviewer_draft(self, claims, elder_id):
        require_role(Claim.from_mapping(claims), ("reviewer",))
        confirmed = [s for s in self.signals.get(elder_id, []) if s.confirmed]
        if not confirmed:
            raise ValueError("该老人还没有已确认信号，无法生成草稿（A4：事实层只放已确认）")
        self._sig_seq += 1
        report_id = "R-%s-%s" % (elder_id, uuid.uuid4().hex[:6])
        rpt = draft_report(report_id, elder_id, self._period(elder_id),
                           self.signals[elder_id], _now_iso())
        self.reports.append(rpt)
        # A-13：出报告的同一时刻顺手把这段时间的对话沉淀成 episodic 记忆。
        # 放这里而不是放日报 GET：写操作不能藏在读接口里（GET 应当可重放、无副作用）。
        distilled = self._distill_period(elder_id)
        return {"status": "ok", "report": self._report_dict(rpt), "distilled": distilled}

    def reviewer_submit(self, claims, report_id):
        rpt = self._get_report(report_id)
        submit_for_review(rpt, claims, _now_iso())
        return {"status": "ok", "report": self._report_dict(rpt)}

    def reviewer_approve(self, claims, report_id, note=""):
        rpt = self._get_report(report_id)
        approve(rpt, claims, _now_iso(), note=note)
        return {"status": "ok", "report": self._report_dict(rpt)}

    def reviewer_reject(self, claims, report_id, note=""):
        rpt = self._get_report(report_id)
        reject(rpt, claims, _now_iso(), note=note)
        return {"status": "ok", "report": self._report_dict(rpt)}

    def reviewer_resolve_alert(self, claims, alert_id, status="resolved"):
        claim = Claim.from_mapping(claims)
        require_role(claim, ("reviewer",))
        if status not in ("resolved", "dismissed"):
            raise ValueError("预警处理状态只能是 resolved / dismissed")
        self.storage.resolve_alert(alert_id, status, claim.elder_id, _now_iso())
        return {"status": "ok", "alert_id": alert_id, "handled": status}

    def audit_pairing(self, claims, day=None, elder_id=None):
        """观测健康（A-07）：当天事件配对汇总，未闭合 span 必须能线上看见。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        return pairing_summary(self.storage, day or _today(), elder_id)

    # ---------- 记忆候选 / 删除 / 蒸馏（A-11 ~ A-13） ----------

    def memory_candidates(self, claims, elder_id, status="pending"):
        """待确认画像队列。pending 之外的也允许查，便于回看谁批的。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        items = self.storage.list_candidates(elder_id, status or None)
        return {"status": "ok", "elder_id": elder_id, "filter": status or "all",
                "candidates": [asdict(c) for c in items]}

    def memory_confirm(self, claims, candidate_id, confirmed=True):
        """确认/驳回候选画像。

        顺序是**先写记忆、再改候选状态**：写记忆失败时候选仍是 pending，可以重试；
        反过来会留下"候选已确认、画像没写"的黑洞——人以为入了库，其实没有。
        """
        claim = Claim.from_mapping(claims)
        require_role(claim, ("reviewer",))
        cand = self.storage.get_candidate(candidate_id)
        if cand is None:
            raise KeyError("候选画像不存在：%s" % candidate_id)
        if cand.status != "pending":
            return {"status": "ok", "candidate_id": candidate_id,
                    "candidate_status": cand.status, "memory_id": "",
                    "note": "已处理过（%s），不重复写画像" % cand.status}

        now = _now_iso()
        if not confirmed:
            self.storage.update_candidate_status(candidate_id, "rejected", claim.elder_id, now)
            return {"status": "ok", "candidate_id": candidate_id,
                    "candidate_status": "rejected", "memory_id": ""}

        memory = candidate_to_memory(cand)
        self.storage.save_memory(memory)
        if not any(m.memory_id == memory.memory_id for m in self.memories):
            self.memories.append(memory)
        self.storage.update_candidate_status(candidate_id, "confirmed", claim.elder_id, now)
        return {"status": "ok", "candidate_id": candidate_id,
                "candidate_status": "confirmed", "memory_id": memory.memory_id,
                "content": memory.content}

    def memory_delete(self, claims, memory_id, reason=""):
        """更正/删除（A-12）：MySQL 只关窗（保留历史可审计），向量库真删点。

        为什么不物理删 MySQL 行：报告、日报、审计都引用了这条记忆，
        物理删会让历史报告的证据悬空。关窗（current=0 + valid_to）既停止召回，又留痕。
        """
        claim = Claim.from_mapping(claims)
        require_role(claim, ("reviewer",))
        target = self._find_memory(memory_id)
        now = _now_iso()

        closed = self.storage.close_memory_version(memory_id, now)
        for m in self.memories:
            if m.memory_id == memory_id:
                m.current = False
                m.valid_to = now

        vector_deleted, degraded = False, ""
        try:
            vector_deleted = bool(self.vector.delete_point(memory_id))
        except Exception as exc:
            # 向量删失败要如实说"没删干净"：此时 MySQL 已关窗，演示链路召回不到，
            # 但真实 Qdrant 里点还在（靠 current 过滤兜住检索），运维需要补删。
            degraded = "%s: %s" % (type(exc).__name__, exc)
            log.warning("向量库删除失败（MySQL 已关窗）：%s" % degraded)

        return {"status": "ok", "memory_id": memory_id,
                "elder_id": target.elder_id, "closed": bool(closed),
                "current": False, "valid_to": now,
                "vector_deleted": vector_deleted, "degraded": degraded,
                "reason": reason}

    def memory_distill(self, claims, elder_id, day=None):
        """把某天对话蒸馏成一条 episodic 记忆（A-13），幂等。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        return self._distill_day(elder_id, day or _today())

    # ---------- 陪伴质量人工评测（人工 rubric，非自动指标） ----------

    def quality_cases(self, claims, elder_id=None, extract=False, limit=10):
        """待评样本：内置演示片段；extract=True 时先从对话记录抽取真实片段追加。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        if extract and elder_id:
            added = self.quality.add_extracted(
                extract_samples(self.messages.get(elder_id, []), elder_id, limit))
            return dict(self.quality.cases(elder_id), extracted_added=added)
        return self.quality.cases(elder_id)

    def quality_submit(self, claims, sample_id, rater, scores, comment="",
                       prompt_version=""):
        """人工提交四维打分；维度/范围校验在 workbench 内，越界抛 ValueError→400。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        return self.quality.submit(sample_id, rater, scores, comment, prompt_version)

    def quality_summary(self, claims, elder_id=None):
        """汇总：样本数/打分人次/各维均分/评分者一致率；空数据 measured=False。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        return self.quality.summary(elder_id)

    def quality_report(self, claims, elder_id=None):
        """导出人工评测对比表（Markdown）；描述性对比，不是 A/B 实验。"""
        require_role(Claim.from_mapping(claims), ("reviewer",))
        return self.quality.report_markdown(elder_id)

    def _distill_day(self, elder_id, day):
        if already_distilled(self.storage, elder_id, day):
            return {"status": "ok", "distilled": False, "reason": "already_distilled",
                    "memory_id": distill_id(elder_id, day), "day": day}
        memory = distill_day(elder_id, day, self.storage.list_turns(elder_id))
        if memory is None:
            return {"status": "ok", "distilled": False, "reason": "no_elder_turns",
                    "memory_id": "", "day": day}
        self.storage.save_memory(memory)
        if not any(m.memory_id == memory.memory_id for m in self.memories):
            self.memories.append(memory)
        return {"status": "ok", "distilled": True, "reason": "",
                "memory_id": memory.memory_id, "day": day,
                "content": memory.content, "anchor": memory.source_anchor}

    def _distill_period(self, elder_id):
        """日报草稿生成时顺手蒸馏：把这段期间有对话的日子各蒸一条。"""
        days = sorted({(s.source_time or "")[:10] for s in self.signals.get(elder_id, [])
                       if (s.source_time or "")[:10]})
        done = []
        for day in days:
            try:
                res = self._distill_day(elder_id, day)
            except Exception as exc:
                # 蒸馏失败不阻塞报告：报告是主线，记忆沉淀是旁路
                log.warning("记忆蒸馏失败（不阻塞报告）%s：%s: %s"
                              % (day, type(exc).__name__, exc))
                continue
            if res.get("distilled"):
                done.append(res["memory_id"])
        return done

    def _find_memory(self, memory_id):
        for elder_id in self.elders:
            for m in self.storage.list_memories(elder_id):
                if m.memory_id == memory_id:
                    return m
        raise KeyError("记忆不存在：%s" % memory_id)

    # ---------- 家属页 ----------

    def family_page(self, claims, elder_id):
        require_role(Claim.from_mapping(claims), ("family",))
        res = views.family_report_view(claims, elder_id, self.reports)
        data = {"status": res.status, "reason": res.reason,
                "elder": self._elder_brief(elder_id), "banner": self.banner()}
        if res.status == "ok":
            data["reports"] = res.data["reports"]
        return data

    # ---------- 工具 ----------

    def _lock_for(self, elder_id):
        """按老人取锁（懒创建）：不同老人互不阻塞，同一老人串行。"""
        with self._locks_guard:
            lock = self._elder_locks.get(elder_id)
            if lock is None:
                lock = threading.Lock()
                self._elder_locks[elder_id] = lock
            return lock

    def _elders_list(self):
        return list(self.elders.values())

    def _elder_brief(self, elder_id):
        e = self.elders.get(elder_id)
        return {"elder_id": elder_id, "name": e.name if e else elder_id,
                "checkin_status": e.checkin_status if e else ""}

    def _latest_date(self, elder_id):
        """默认看"最近有数据的那天"，避免用今天空数据冒充"无信号"。"""
        times = [s.source_time for s in self.signals.get(elder_id, []) if s.source_time]
        return max(times)[:10] if times else _today()

    def _utterance_map(self, elder_id):
        """anchor → 原句的检索池。读库有真数据时**不能**再掺 seed 原文，
        否则日报可能把演示句子当成这次对话的出处（证据张冠李戴）。"""
        texts = [m["text"] for m in self.messages.get(elder_id, [])
                 if m.get("role") == "elder"]
        if self.data_source != "storage":
            texts = list(seed.UTTERANCES.get(elder_id, [])) + texts
        return {elder_id: texts}

    def _period(self, elder_id):
        dates = sorted({s.source_time[:10] for s in self.signals.get(elder_id, [])
                        if s.source_time})
        if not dates:
            return _today()
        return "%s ~ %s" % (dates[0], dates[-1])

    def _get_report(self, report_id):
        for r in self.reports:
            if r.report_id == report_id:
                return r
        raise KeyError("报告不存在：%s" % report_id)

    @staticmethod
    def _signal_dict(s):
        return {"signal_id": s.signal_id, "elder_id": s.elder_id,
                "signal_type": s.signal_type, "content": s.content,
                "source_anchor": s.source_anchor, "source_time": s.source_time,
                "confirmed": s.confirmed}

    @staticmethod
    def _report_dict(r):
        return {"report_id": r.report_id, "elder_id": r.elder_id, "period": r.period,
                "status": r.status, "layers": r.layers, "draft_ms": r.draft_ms,
                "reviewer": r.reviewer, "reviewed_at": r.reviewed_at,
                "published_at": r.published_at, "audit": r.audit,
                "confirmed_count": r.confirmed_count}
