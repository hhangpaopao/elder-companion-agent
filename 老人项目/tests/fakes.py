"""测试共享桩对象（唯一定义源，测试之间不再互相 import）。

这些是测试里造的确定性替身，不是 mock 编造的效果证据。
"""

from elder_agent.processor.retrieval.retrieval import HybridRetriever


class FakeSearch:
    """测试用关键词路：返回固定 payload，并记录下推的权限范围。"""

    def __init__(self, payloads=None, error=None):
        self.payloads = payloads or []
        self.error = error
        self.calls = []

    def keyword_search(self, query, top_k=20, elder_ids=None):
        self.calls.append((query, top_k, tuple(elder_ids or [])))
        if self.error:
            raise self.error
        return self.payloads


class FakeVector:
    def __init__(self, payloads=None, error=None):
        self.payloads = payloads or []
        self.error = error
        self.calls = []

    def vector_search(self, vector, top_k=20, elder_ids=None):
        self.calls.append((tuple(vector), top_k, tuple(elder_ids or [])))
        if self.error:
            raise self.error
        return self.payloads


class FakeEmbedding:
    def embed(self, text):
        return [0.1, 0.2]


def payload(mid, elder="E001", layer="episodic", anchor="原文",
            time="2026-11-01", current=True):
    return {
        "memory_id": mid, "elder_id": elder, "layer": layer,
        "content": "关于 %s 的记忆" % mid, "source_anchor": anchor,
        "source_time": time, "current": current,
    }


def make_retriever(kw=None, vec=None, **kwargs):
    return HybridRetriever(
        search=FakeSearch(kw or []), vector=FakeVector(vec or []),
        embedding=FakeEmbedding(), **kwargs
    )


CLAIM_OK = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
CLAIM_OUT = {"elder_id": "E004", "role": "elder", "checkin_status": "退住"}


class CountingLLM:
    """计数型 mock LLM：验证闸门拒绝时确实没调生成。"""

    def __init__(self):
        self.calls = 0

    def generate(self, prompt, model=None):
        self.calls += 1
        return "mock 回复：" + prompt


class UsageLLM:
    """带用量的 LLM 替身：模拟千问返回 usage，验证 token 采集链路。"""

    def __init__(self, usage=None):
        self.last_usage = usage
        self.calls = 0

    def generate(self, prompt, model=None):
        self.calls += 1
        return "带用量的回复"


class FakeLangfuseSpan:
    def __init__(self, kwargs):
        self.kwargs = kwargs
        self.updates = []
        self.ended = False

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def end(self):
        self.ended = True


class FakeLangfuseClient:
    """Langfuse 客户端替身：只记录调用，不联网（不是"已上报成功"的证据）。"""

    def __init__(self, fail=False):
        self.fail = fail
        self.spans = []
        self.seeds = []
        self.flushed = 0

    def create_trace_id(self, seed):
        import hashlib
        self.seeds.append(seed)
        return hashlib.md5(str(seed).encode()).hexdigest()   # 32 位小写 hex，符合 W3C

    def start_observation(self, **kwargs):
        if self.fail:
            raise RuntimeError("langfuse 不可达")
        span = FakeLangfuseSpan(kwargs)
        self.spans.append(span)
        return span

    def flush(self):
        self.flushed += 1
