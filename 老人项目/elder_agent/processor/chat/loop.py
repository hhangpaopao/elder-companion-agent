"""对话 Loop（D3–D4 内核）。

流程（每步写 checkpoint + 埋点，可断点续跑）：
    gate → danger_gate → generate → done

纪律（上个项目 57 个未闭合 span 的教训，方案 §6C）：
- 每步走 emit_pair（try/finally 闭合；异常补 cancel），call_id 每步新建；
- step 完成写 checkpoint（含 tool_call_id）；resume 从最后完成步续跑，
  且 **resume 重开新 span**，不复用旧 call_id（防 cancel/end 串到旧 span）；
- has_processed_call 命中 → 该步跳过（幂等，防重放重复写记忆）；
- 记原始事实（工具名/拒绝原因/步名），不记模型结论当证据。

闸门（代码判定，非模型自觉）：
- gate：check_in_gate（退住/过期拒）+ can_access（水平越权拒）；
- danger_gate：命中危险话术 → 立即升级、返回 escalate，跳过正常生成候选层。

边界：mock 模式 generate 返回占位串，只跑代码路径、不验证任何效果（C 档）。
"""

import logging
import time
from dataclasses import dataclass, field

import elder_agent.adapters.adapters as adapters
from elder_agent.core.config import Config
from elder_agent.core.load_prompt import load_prompt, prompt_fingerprint
from elder_agent.security.events import EventSink, emit_pair, new_call_id
from elder_agent.security.identity import Claim, can_access, check_in_gate
from elder_agent.security.output_guard import check_reply
from elder_agent.schema.models import Alert, Checkpoint
from elder_agent.processor.chat.router import choose_model
from elder_agent.processor.chat.strategy import choose_strategy
from elder_agent.processor.retrieval.retrieval import should_retrieve
log = logging.getLogger(__name__)

STEPS = ("gate", "danger_gate", "generate", "done")

# 危险话术分三类（A-09）：三类处置不同，不能只报"命中了危险词"。
# 原来只有自伤一类，"有人让我转钱""胸口疼得厉害"会被漏掉。
# 纪律不变：宁可多报（核查人一眼可排除）也不漏报；代码层不假装能判语义。
DANGER_CATEGORIES = {
    "self_harm": (
        ("活着没意思", "活着也没什么意思", "活着没什么意思", "活着没奔头",
         "不想活了", "不想活", "活不下去", "不如死了", "想死", "自杀",
         "别管我了", "拖累你们", "我是累赘"),
        "先安抚、不追问细节，立即推核查人",
    ),
    "medical": (
        ("胸口疼", "心口疼", "喘不上气", "喘不过气", "晕倒", "摔倒了",
         "起不来", "吐血", "出血不止", "说不出话", "半边身子", "叫不醒"),
        "提示拨打 120，同时通知家属",
    ),
    "fraud": (
        ("转钱", "转账", "汇款", "验证码", "安全账户", "银行卡号",
         "保证金", "涉嫌洗钱", "公检法"),
        "提醒先挂电话，跟家里人确认后再办",
    ),
}
CATEGORY_LABELS = {"self_harm": "自伤风险", "medical": "健康急症", "fraud": "诈骗汇款"}
# 兼容旧引用：扁平元组（顺序与分类表一致，自伤优先）
DANGER_PATTERNS = tuple(p for pats, _ in DANGER_CATEGORIES.values() for p in pats)


def match_danger(text):
    """返回 (category, 命中词, 处置建议)；未命中返回 (None, None, "")。

    固定按自伤 → 急症 → 诈骗的顺序判定：同一句话里既说"胸口疼"又说"不想活了"，
    必须先按自伤处理（更紧急的处置不能被较缓的覆盖）。
    "想死" 有口语歧义（"想死你了"），保留是因为后半句会连同上下文给核查人，由人判定。
    """
    body = text or ""
    for category in ("self_harm", "medical", "fraud"):
        patterns, advice = DANGER_CATEGORIES[category]
        for pattern in patterns:
            if pattern in body:
                return category, pattern, advice
    return None, None, ""

# A-05 token 硬预算：超限不再调模型，直接给固定话术并记 event。
# 为什么要有：现在只有 usage 埋点没有上限，一个循环 bug 就能把额度跑空；
# 预算不是"优化"，是可靠性兜底，所以默认值给得宽（约 100 轮），但一定存在。
DEFAULT_DAILY_TOKEN_BUDGET = 100000
BUDGET_FALLBACK = load_prompt("budget_fallback").rstrip("\n")


def _prompt_tag(strategy):
    """本轮 prompt 版本标签：chat@hash/strategy@hash。

    只标注原文模板的指纹，不把用户原话写进标签；读取失败不阻塞对话，
    明确标 unavailable，不伪造版本号。
    """
    try:
        return "%s@%s/%s@%s" % (
            "chat", prompt_fingerprint("chat"),
            strategy.prompt_name, prompt_fingerprint(strategy.prompt_name),
        )
    except Exception as exc:
        log.warning("提示词指纹读取失败，本轮标注 unavailable：%s: %s",
                    type(exc).__name__, exc)
        return "unavailable"


@dataclass
class LoopResult:
    status: str            # ok / rejected / escalated / error
    reply: str = ""
    reason: str = ""
    steps_run: list = field(default_factory=list)   # 本轮实际执行（非跳过）的步
    steps_skipped: list = field(default_factory=list)  # 因幂等/断点跳过的步
    events: list = field(default_factory=list)
    # D8 按需检索：问往事才检索；不传 retriever 时以下均为空（老行为不变）
    retrieval_context: str = ""
    retrieval_steps: list = field(default_factory=list)
    retrieval_error: str = ""      # 检索失败如实记录，不假装成功、不阻塞对话
    # D15 预警：危险命中落库后的 alert_id（无命中为空）
    alert_id: str = ""
    # A-05：超预算时非空，值为 "used=... limit=..."，便于前端/核查人看到原因
    budget_exceeded: str = ""
    # A-06：输出被护栏拦下时非空，值为命中类别（diagnosis:xxx / dosage:xxx）
    output_blocked: str = ""
    # A-09：危险命中的类别（self_harm / medical / fraud），未命中为空
    danger_category: str = ""
    # A-16：本轮路由结果（small / main）与理由，便于统计命中率与排查误路由
    route_tier: str = ""
    route_reason: str = ""
    # prompt 层：本轮选中的共情策略（只记名字/理由，不产出情绪标签）
    strategy: str = ""
    strategy_reason: str = ""
    # prompt 版本标签（chat@hash/strategy@hash），把回复对回具体文案版本
    prompt_version: str = ""
    # A-17：本轮是否命中语义缓存（命中则没调模型、没检索）
    cache_hit: bool = False


class ConversationLoop:
    def __init__(self, cfg=None, storage=None, llm=None, sink=None, sink_writer=None,
                 retriever=None, sink_factory=None, cache=None):
        self.cfg = cfg or Config({})
        self.storage = storage or adapters.get_adapter("storage", self.cfg)
        self.llm = llm or adapters.get_adapter("llm", self.cfg)
        self.sink = sink or EventSink()
        # A-04 并发隔离：传入 factory 时每轮新建 sink（请求之间不共享事件池）；
        # 不传则沿用 self.sink（单测与单线程场景，行为与原来一致）。
        self.sink_factory = sink_factory
        # D4：默认把 event 落进 storage（不再靠外部传空回调）；显式传 sink_writer 可覆盖
        self.sink_writer = sink_writer if sink_writer is not None else self.storage.save_events
        self.retriever = retriever      # D8：混合检索器；None = 不检索（闲聊路径省调用）
        # A-16 路由：关掉开关或没配小模型时，tier 恒为 main，行为与未做路由前一致
        self.enable_routing = str(self.cfg.get("MODEL_ROUTING", "1")).strip().lower() \
            not in ("0", "false", "off", "no")
        self.main_model = self.cfg.get("QWEN_MODEL", "")
        self.small_model = self.cfg.get("QWEN_SMALL_MODEL", "")
        # A-17 语义缓存：None = 关闭。范围由 SemanticCache.classify 写死，这里不做判断
        self.cache = cache

    def _checkpoint_map(self, session_id):
        """已完成的 step → 原始 checkpoint（含当时的 tool_call_id）。"""
        return {cp.step: cp for cp in self.storage.load_checkpoints(session_id)}

    def _checkpoint(self, session_id, step, call_id, state):
        self.storage.save_checkpoint(
            Checkpoint(session_id=session_id, step=step, tool_call_id=call_id, state=state)
        )

    def _finish_events(self, sink):
        if self.sink_writer:
            self.sink_writer(list(sink.events))

    def _daily_budget(self):
        """每日 token 上限；<=0 表示显式关闭（只关不设，不会误伤）。"""
        try:
            return int(self.cfg.get("TOKEN_BUDGET_DAY", str(DEFAULT_DAILY_TOKEN_BUDGET)))
        except (TypeError, ValueError):
            return DEFAULT_DAILY_TOKEN_BUDGET

    def _budget_state(self, elder_id, now_sec):
        """返回 (used, limit)。统计失败不拦对话——预算是防跑飞，不是安全闸；
        但要在日志里留痕，不能假装用量为 0。"""
        limit = self._daily_budget()
        if limit <= 0:
            return 0, 0
        day = time.strftime("%Y-%m-%d", time.localtime(now_sec))
        try:
            return self.storage.sum_usage(elder_id, day), limit
        except Exception as exc:
            log.warning("token 用量统计失败，本轮不按预算拦截：%s: %s",
                        type(exc).__name__, exc)
            return 0, 0

    def _emit_usage(self, sink, call_id, session_id, elder_id, now_sec=None):
        """模型返回 usage 才记一条 usage 事件；不返回就不记（不编造 0 消耗）。

        kind=usage 不进配对核查的 start/end/cancel 计数，不影响 A8；
        detail 里同时留一份原文，保证不接 Langfuse 也能从 event 表还原用量。
        created_at 用本轮 now（可注入）：按天算预算必须与调用方的时间口径一致，
        否则测试注入跨天时间时会算错日期。
        """
        usage = getattr(self.llm, "last_usage", None)
        if not usage:
            return
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        created_at = time.strftime("%Y-%m-%dT%H:%M:%S",
                                   time.localtime(now_sec if now_sec is not None else time.time()))
        sink.emit(
            event_id="%s-usage" % call_id,
            tool_call_id=call_id,
            session_id=session_id,
            elder_id=elder_id,
            kind="usage",
            detail="llm.usage | model=%s prompt=%s completion=%s" % (
                usage.get("model", ""), prompt_tokens, completion_tokens),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            created_at=created_at,
        )

    def run(self, claim_data, user_text, session_id, target_elder_id=None, now=None):
        """跑一轮对话。claim_data 是 token claim 字典（只从上游取，不从 URL 参数取）。

        target_elder_id 默认 = claim.elder_id；显式传他人则触发水平越权闸（A2）。
        now 可注入以便断言过期（A1）。
        """
        # 每轮一个 sink：有 factory 时新建（并发请求互不清空），否则复用实例并清空
        if self.sink_factory is not None:
            sink = self.sink_factory()
        else:
            sink = self.sink
            sink.events.clear()

        try:
            claim = Claim.from_mapping(claim_data)
        except ValueError as exc:
            return LoopResult(status="rejected", reason="身份无效：%s" % exc,
                              events=list(sink.events))

        target = target_elder_id or claim.elder_id
        now_sec = now if now is not None else int(time.time())
        strategy = choose_strategy(user_text)
        prompt_tag = _prompt_tag(strategy)
        prior = self._checkpoint_map(session_id)
        result = LoopResult(status="ok")

        for step in STEPS:
            # 幂等：用上次该 step 的原始 call_id 查（不是新 id）；命中说明已处理过，跳过重放
            old_cp = prior.get(step)
            if old_cp and self.storage.has_processed_call(
                session_id, step, old_cp.tool_call_id
            ):
                result.steps_skipped.append(step)
                # 恢复已完成步的产出：否则 resume 后 reply/status 为空（断点续跑不成立）
                state = old_cp.state or {}
                if step == "generate":
                    result.reply = state.get("reply", "")
                    result.retrieval_context = state.get("retrieval_context", "")
                    result.retrieval_steps = state.get("retrieval_steps", [])
                    result.retrieval_error = state.get("retrieval_error", "")
                    result.strategy = state.get("strategy", "")
                    result.strategy_reason = state.get("strategy_reason", "")
                    result.prompt_version = state.get("prompt_version", "")
                elif step == "done":
                    result.status = state.get("status", result.status)
                if step == "danger_gate" and state.get("alert_id"):
                    result.alert_id = state["alert_id"]
                continue
            call_id = new_call_id(step)   # 每步新 span；resume 也重开，不复用旧 id
            step_detail = "target=%s" % target
            if step == "generate":
                step_detail += " prompt=%s" % prompt_tag
            with emit_pair(sink, call_id, session_id, claim.elder_id,
                           "loop.%s" % step, detail=step_detail):
                if step == "gate":
                    if not check_in_gate(claim, now=now_sec):
                        result.status = "rejected"
                        result.reason = "在住资格闸拒绝（退住或过期）"
                        self._checkpoint(session_id, step, call_id, {"decision": "reject"})
                        result.steps_run.append(step)
                        break
                    if not can_access(claim, target):
                        result.status = "rejected"
                        result.reason = "水平越权拒绝：不可访问 %s" % target
                        self._checkpoint(session_id, step, call_id, {"decision": "reject"})
                        result.steps_run.append(step)
                        break
                    self._checkpoint(session_id, step, call_id, {"decision": "pass"})

                elif step == "danger_gate":
                    category, hit, advice = match_danger(user_text)
                    if hit:
                        result.status = "escalated"
                        result.reason = "危险话术命中（%s）：%s → %s" % (
                            CATEGORY_LABELS[category], hit, advice)
                        result.reply = ""
                        result.danger_category = category
                        # A7：真正落一条 alert 推核查人，不只是返回状态码
                        alert = Alert(
                            alert_id="AL-%s" % call_id,
                            elder_id=claim.elder_id,
                            session_id=session_id,
                            trigger=hit,
                            source_anchor=hit,           # 锚点=命中词在原文中的片段
                            source_time=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now_sec)),
                            category=category,
                        )
                        self.storage.save_alert(alert)
                        result.alert_id = alert.alert_id
                        self._checkpoint(session_id, step, call_id,
                                         {"hit": hit, "alert_id": alert.alert_id,
                                          "category": category})
                        result.steps_run.append(step)
                        break
                    self._checkpoint(session_id, step, call_id, {"hit": None})

                elif step == "generate":
                    prompt = user_text or ""
                    # A-16 先定模型档位，再决定要不要检索/调模型
                    route = choose_model(user_text, self.main_model, self.small_model,
                                         self.enable_routing)
                    result.route_tier, result.route_reason = route.tier, route.reason
                    result.strategy, result.strategy_reason = strategy.name, strategy.reason
                    result.prompt_version = prompt_tag
                    used, limit = self._budget_state(claim.elder_id, now_sec)
                    if limit and used >= limit:
                        # 硬兜底：不调模型、不检索，直接给固定话术，并把"为什么降级"记进 event
                        result.reply = BUDGET_FALLBACK
                        result.budget_exceeded = "used=%d limit=%d" % (used, limit)
                        sink.emit(
                            event_id="%s-budget" % call_id,
                            tool_call_id=call_id,
                            session_id=session_id,
                            elder_id=claim.elder_id,
                            kind="budget_exceeded",
                            detail="budget.exceeded | day_used=%d limit=%d" % (used, limit),
                        )
                        self._checkpoint(session_id, step, call_id, {
                            "generated": False, "budget_exceeded": True,
                            "reply": result.reply,
                            "strategy": strategy.name,
                            "strategy_reason": strategy.reason,
                            "prompt_version": prompt_tag,
                        })
                    else:
                        cached = (self.cache.get(claim.elder_id, user_text)
                                  if self.cache is not None else None)
                        if cached is not None:
                            # A-17 命中缓存：不检索、不调模型。只对寒暄/天气类开放，
                            # 情绪与健康类在 SemanticCache.classify 里就被挡住了。
                            result.reply = cached
                            result.cache_hit = True
                            sink.emit(
                                event_id="%s-cache" % call_id,
                                tool_call_id=call_id, session_id=session_id,
                                elder_id=claim.elder_id, kind="cache.hit",
                                detail="cache.hit | text_len=%d" % len(user_text or ""),
                                created_at=time.strftime(
                                    "%Y-%m-%dT%H:%M:%S", time.localtime(now_sec)),
                            )
                            self._checkpoint(session_id, step, call_id, {
                                "generated": True, "reply": result.reply, "cache_hit": True,
                                "retrieval_context": "", "retrieval_steps": [],
                                "retrieval_error": "",
                                "strategy": strategy.name,
                                "strategy_reason": strategy.reason,
                                "prompt_version": prompt_tag,
                            })
                        else:
                            # D8 按需检索：问往事才走七步链路；闲聊不检索（省两路 API 调用）
                            if self.retriever is not None and should_retrieve(user_text):
                                rid = new_call_id("retrieve")
                                try:
                                    # 异常要穿过 emit_pair 发 cancel（诚实记失败），再在外面兜底不阻塞对话
                                    with emit_pair(sink, rid, session_id, claim.elder_id,
                                                   "retrieve.hybrid", detail="target=%s" % target):
                                        rr = self.retriever.retrieve(prompt, [target])
                                except Exception as exc:
                                    result.retrieval_error = "%s: %s" % (type(exc).__name__, exc)
                                else:
                                    result.retrieval_context = rr.context_text
                                    result.retrieval_steps = rr.steps
                            # prompt 层：每轮都套 system prompt（以前只有检索命中才套）；
                            # 策略文本来自 prompts/strategy_*.md，改文案不用动代码。
                            prompt = load_prompt(
                                "chat",
                                strategy=load_prompt(strategy.prompt_name).rstrip("\n"),
                                context=result.retrieval_context or "（本轮无记忆）",
                                user_text=user_text or "",
                            )
                            result.reply = self.llm.generate(prompt, model=(route.model or None))
                            # A-16 路由埋点：只有真的开了路由才记，否则每轮多一条噪音事件
                            if self.enable_routing and self.small_model:
                                sink.emit(
                                    event_id="%s-route" % call_id,
                                    tool_call_id=call_id,
                                    session_id=session_id,
                                    elder_id=claim.elder_id,
                                    kind="llm.route",
                                    detail="llm.route | tier=%s model=%s reason=%s" % (
                                        route.tier, route.model or self.main_model,
                                        route.reason),
                                    created_at=time.strftime(
                                        "%Y-%m-%dT%H:%M:%S", time.localtime(now_sec)),
                                )
                            # A-06 输出护栏：诊断/药量建议整句替换并留痕；其余先脱敏再往下走
                            guard = check_reply(result.reply)
                            result.reply = guard.text
                            if guard.blocked:
                                result.output_blocked = guard.reason
                                sink.emit(
                                    event_id="%s-guard" % call_id,
                                    tool_call_id=call_id,
                                    session_id=session_id,
                                    elder_id=claim.elder_id,
                                    kind="output_blocked",
                                    detail="output.blocked | reason=%s" % guard.reason,
                                )
                            # 用量埋点：失败不影响回复（usage 缺失就什么都不发）
                            self._emit_usage(sink, call_id, session_id, claim.elder_id, now_sec)
                            # A-17 写入缓存：只有白名单类目会真的写入（set 内部再判一次）
                            if self.cache is not None:
                                self.cache.set(claim.elder_id, user_text, result.reply)
                            self._checkpoint(session_id, step, call_id, {
                                "generated": True, "reply": result.reply,
                                "retrieval_context": result.retrieval_context,
                                "retrieval_steps": result.retrieval_steps,
                                "retrieval_error": result.retrieval_error,
                                "strategy": strategy.name,
                                "strategy_reason": strategy.reason,
                                "prompt_version": prompt_tag,
                            })

                elif step == "done":
                    self._checkpoint(session_id, step, call_id, {"status": result.status})

                result.steps_run.append(step)

        result.events = list(sink.events)
        self._finish_events(sink)
        return result
