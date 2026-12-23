"""六类云依赖的适配器接口 + mock 内存实现。

接口 = real 与 mock 共用的契约；D1 只实现 mock 后端，能跑通代码路径。
real 适配器未实现：config 判定为 real 时，get_adapter() 明确抛 NotImplementedError，
不静默降级成 mock 冒充成功（反方第③条：调试可复现 ≠ 评测可复现）。
"""

from functools import wraps
import threading

from elder_agent.core.config import Config

MODES = ("mock", "real")


def _locked(fn):
    """内存替身也要线程安全：A-04 并发测试会直接用它，seq/列表分配不能竞态。"""
    @wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class AdapterError(RuntimeError):
    pass


# ---------- 接口（real 与 mock 共用的契约）----------

class StorageAdapter:
    """MySQL：三层记忆 / 画像 / event / checkpoint / 对话原文的持久化。"""
    def save_memory(self, memory): raise NotImplementedError
    def list_memories(self, elder_id, layer=None): raise NotImplementedError
    def close_memory_version(self, memory_id, valid_to): raise NotImplementedError  # 冲突版本：关旧窗
    def list_signals(self, elder_id): raise NotImplementedError

    # A-01 对话原文：日报证据、记忆锚点、主动关怀判断、回放、评测用例的共同依据
    def save_turns(self, turns): raise NotImplementedError
    def list_turns(self, elder_id, limit=None): raise NotImplementedError
    # A-01 收尾：90 天清理。数/删分离——dry-run 只调 count，绝不碰写方法。
    def count_turns_before(self, cutoff, elder_id=None): raise NotImplementedError
    def delete_turns_before(self, cutoff, elder_id=None): raise NotImplementedError

    # A-01 信号落库：抽到即写；核查人确认/撤回单独更新（不连带重写整行）
    def save_signal(self, signal): raise NotImplementedError
    def update_signal_confirmed(self, signal_id, confirmed): raise NotImplementedError

    # A-11 候选画像：先落候选表，人确认后才转成 memory（未确认结构上进不了检索）
    def save_candidate(self, candidate): raise NotImplementedError
    def list_candidates(self, elder_id, status=None): raise NotImplementedError
    def get_candidate(self, candidate_id): raise NotImplementedError
    def update_candidate_status(self, candidate_id, status, reviewed_by, reviewed_at): raise NotImplementedError

    # A-02 启动加载：库里有老人名册就用库里的
    def list_elders(self): raise NotImplementedError

    # D3 断点恢复：每步写 checkpoint；按 (session, step, tool_call_id) 幂等去重
    def save_checkpoint(self, checkpoint): raise NotImplementedError
    def load_checkpoints(self, session_id): raise NotImplementedError
    def has_processed_call(self, session_id, step, tool_call_id): raise NotImplementedError

    # D4 埋点落库：event 写 event 表，按 session 读回做配对核查（§6C 第5条 / A8）
    def save_events(self, events): raise NotImplementedError
    def list_events(self, session_id): raise NotImplementedError
    # A-07 观测健康：按天取全部事件（跨 session），用于配对核查面板
    def list_events_by_day(self, day, elder_id=None): raise NotImplementedError
    # A-05 token 预算：按天汇总该老人的 usage 事件（返回整数，无数据为 0）
    def sum_usage(self, elder_id, day): raise NotImplementedError

    # D15 预警（A7）：危险话术命中立即落库；处理走两步确认（A6）
    def save_alert(self, alert): raise NotImplementedError
    def list_alerts(self, elder_id, status=None): raise NotImplementedError
    def resolve_alert(self, alert_id, status, handled_by, handled_at): raise NotImplementedError


class SearchAdapter:
    """Elasticsearch：BM25 关键词召回。

    D7 权限前置：elder_ids 必须作为查询过滤条件下推，不是召回完再筛。
    """
    def keyword_search(self, query, top_k=20, elder_ids=None): raise NotImplementedError


class VectorAdapter:
    """Qdrant：向量召回。elder_ids 同 SearchAdapter，作为 query_filter 下推。"""
    def vector_search(self, vector, top_k=20, elder_ids=None): raise NotImplementedError

    def delete_point(self, memory_id):
        """A-12 记忆删除：按 memory_id 删向量点。

        没实现就明确抛 NotImplementedError，返回 False 会被上层当成"删掉了"，
        那样检索仍召回已删记忆，是静默的数据不一致。
        """
        raise NotImplementedError("当前向量适配器不支持按 memory_id 删除")


class CacheAdapter:
    """Redis：会话缓存；连不上静默降级，不阻塞主流程。"""
    def get(self, key): raise NotImplementedError
    def set(self, key, value, ttl=None): raise NotImplementedError


class EmbeddingAdapter:
    """embedding:8081：本地向量服务。"""
    def embed(self, text): raise NotImplementedError


class LLMAdapter:
    """千问：生成与判断。model 由 A-16 路由传入，None = 用默认主模型。"""
    def generate(self, prompt, model=None): raise NotImplementedError


# ---------- mock 实现 ----------

class MockStorage(StorageAdapter):
    def __init__(self):
        self._lock = threading.RLock()
        self.memories = []
        self.signals = []
        self.turns = []                # A-01：对话原文
        self.checkpoints = {}          # (session_id, step) -> Checkpoint
        self.processed_calls = set()   # (session_id, step, tool_call_id)
        self.events = []               # D4：落库前的 event 列表
        self.alerts = []               # D15：预警记录
        self.candidates = []           # A-11：候选画像（未确认）

    # A-01：mock 下分配自增序号，行为与库一致（便于测试断言顺序）
    def save_turns(self, turns):
        for t in turns:
            t.turn_id = len(self.turns) + 1
            self.turns.append(t)

    def list_turns(self, elder_id, limit=None):
        rows = [t for t in self.turns if t.elder_id == elder_id]
        return rows[-limit:] if limit else rows

    def count_turns_before(self, cutoff, elder_id=None):
        return sum(1 for t in self.turns
                   if t.created_at and t.created_at < cutoff
                   and (elder_id is None or t.elder_id == elder_id))

    def delete_turns_before(self, cutoff, elder_id=None):
        keep = [t for t in self.turns
                if not (t.created_at and t.created_at < cutoff
                        and (elder_id is None or t.elder_id == elder_id))]
        removed = len(self.turns) - len(keep)
        self.turns = keep
        return removed

    def save_signal(self, signal):
        for i, s in enumerate(self.signals):
            if s.signal_id == signal.signal_id:
                self.signals[i] = signal
                return
        self.signals.append(signal)

    def update_signal_confirmed(self, signal_id, confirmed):
        for s in self.signals:
            if s.signal_id == signal_id:
                s.confirmed = bool(confirmed)
                return True
        return False

    def list_elders(self):
        # mock 没有 elder 表：名册来自 seed，返回空表示"库里没有名册"
        return []

    def save_candidate(self, candidate):
        for i, c in enumerate(self.candidates):
            if c.candidate_id == candidate.candidate_id:
                self.candidates[i] = candidate
                return
        self.candidates.append(candidate)

    def list_candidates(self, elder_id, status=None):
        return [c for c in self.candidates
                if c.elder_id == elder_id and (status is None or c.status == status)]

    def get_candidate(self, candidate_id):
        return next((c for c in self.candidates if c.candidate_id == candidate_id), None)

    def update_candidate_status(self, candidate_id, status, reviewed_by, reviewed_at):
        for c in self.candidates:
            if c.candidate_id == candidate_id:
                c.status = status
                c.reviewed_by = reviewed_by
                c.reviewed_at = reviewed_at
                return True
        return False

    def save_alert(self, alert):
        self.alerts.append(alert)

    def list_alerts(self, elder_id, status=None):
        return [a for a in self.alerts
                if a.elder_id == elder_id and (status is None or a.status == status)]

    def resolve_alert(self, alert_id, status, handled_by, handled_at):
        for a in self.alerts:
            if a.alert_id == alert_id:
                a.status = status
                a.handled_by = handled_by
                a.handled_at = handled_at
                return True
        return False

    def save_memory(self, memory):
        # 按 memory_id 覆盖而不是无条件追加：候选确认可能重试、蒸馏可能重跑，
        # 重复 append 会造出两条同 id 的记忆（真实库那边是主键冲突，行为要一致）
        for i, m in enumerate(self.memories):
            if m.memory_id == memory.memory_id:
                self.memories[i] = memory
                return
        self.memories.append(memory)

    def list_memories(self, elder_id, layer=None):
        return [m for m in self.memories
                if m.elder_id == elder_id and (layer is None or m.layer == layer)]

    def close_memory_version(self, memory_id, valid_to):
        for m in self.memories:
            if m.memory_id == memory_id:
                m.current = False
                m.valid_to = valid_to
                return True
        return False

    def list_signals(self, elder_id):
        return [s for s in self.signals if s.elder_id == elder_id]

    def save_checkpoint(self, checkpoint):
        self.checkpoints[(checkpoint.session_id, checkpoint.step)] = checkpoint
        self.processed_calls.add(
            (checkpoint.session_id, checkpoint.step, checkpoint.tool_call_id)
        )

    def load_checkpoints(self, session_id):
        return [cp for (sid, _), cp in self.checkpoints.items() if sid == session_id]

    def has_processed_call(self, session_id, step, tool_call_id):
        return (session_id, step, tool_call_id) in self.processed_calls

    def save_events(self, events):
        # 与库一致：内存里也分配自增 seq，让"顺序"有唯一依据可断言
        for ev in events:
            if ev.seq is None:
                ev.seq = len(self.events) + 1
            self.events.append(ev)

    def list_events(self, session_id):
        return [ev for ev in self.events if ev.session_id == session_id]

    def sum_usage(self, elder_id, day):
        total = 0
        for ev in self.events:
            if ev.elder_id != elder_id or ev.kind != "usage":
                continue
            if day and not (ev.created_at or "").startswith(day):
                continue
            total += (ev.prompt_tokens or 0) + (ev.completion_tokens or 0)
        return total

    def list_events_by_day(self, day, elder_id=None):
        return [ev for ev in self.events
                if (not day or (ev.created_at or "").startswith(day))
                and (elder_id is None or ev.elder_id == elder_id)]


# 内存替身的读写同样串行：并发测试下 seq 分配与列表 append 会竞态
_MOCK_METHODS = (
    "save_alert", "list_alerts", "resolve_alert", "save_memory", "list_memories",
    "close_memory_version", "list_turns", "save_turns", "save_signal",
    "count_turns_before", "delete_turns_before",
    "update_signal_confirmed", "list_elders", "list_signals", "save_checkpoint",
    "load_checkpoints", "has_processed_call", "save_events", "list_events",
    "list_events_by_day", "sum_usage",
    "save_candidate", "list_candidates", "get_candidate", "update_candidate_status",
)
for _name in _MOCK_METHODS:
    setattr(MockStorage, _name, _locked(getattr(MockStorage, _name)))


class MockSearch(SearchAdapter):
    def keyword_search(self, query, top_k=20, elder_ids=None):
        return []    # 不验证检索效果；返回空是明确的"未实现效果"，不编造结果


class MockVector(VectorAdapter):
    def __init__(self):
        # A-12：记录已删除的 memory_id，让"删完召回不到"能被测试断言
        self.deleted = set()

    def vector_search(self, vector, top_k=20, elder_ids=None):
        return []    # 同上；测试要验证融合逻辑时注入 FakeSearch/FakeVector，不靠 mock 编造结果

    def delete_point(self, memory_id):
        self.deleted.add(memory_id)
        return True


class MockCache(CacheAdapter):
    def __init__(self):
        self._data = {}

    def get(self, key):
        return self._data.get(key)

    def set(self, key, value, ttl=None):
        self._data[key] = value


class MockEmbedding(EmbeddingAdapter):
    def embed(self, text):
        # 固定长度零向量：只让代码路径跑通，不代表任何语义（失败如实）
        return [0.0] * 8


class MockLLM(LLMAdapter):
    def generate(self, prompt, model=None):
        return "[mock] 未接千问，此处仅为代码路径占位，不是模型输出"


_ADAPTER_FACTORIES = {
    "storage": MockStorage,
    "search": MockSearch,
    "vector": MockVector,
    "cache": MockCache,
    "embedding": MockEmbedding,
    "llm": MockLLM,
}


def get_adapter(name, config=None):
    """按 name 取适配器。mock 模式返回内存实现；real 模式返回真云适配器。

    real 模式失败明确抛错，绝不降级成 mock（反方第③条）：
    - 缺连接项 → config.require() 抛 RuntimeError；
    - 未校准的服务名（ES 索引/Qdrant collection）→ real_adapters 抛 AdapterError；
    - 连接失败 → 各适配器抛 AdapterError。
    """
    if name not in _ADAPTER_FACTORIES:
        raise AdapterError("未知适配器：%s（可选：%s）" % (name, ", ".join(_ADAPTER_FACTORIES)))
    config = config or Config({})
    if config.mode == "real":
        from elder_agent.adapters.real_adapters import REAL_FACTORIES   # 延迟导入：mock 模式零第三方依赖
        if name not in REAL_FACTORIES:
            raise AdapterError("real 模式缺少适配器实现：%s" % name)
        return REAL_FACTORIES[name](config)
    return _ADAPTER_FACTORIES[name]()
