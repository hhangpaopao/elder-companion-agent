"""A-17 语义缓存：范围写死的断言。

最关键的一条不是"命中率多少"，而是**黑名单类目 0 命中**：
老人说"我难受"如果拿回上次"今天天气真好"，是事故。所以这里既验写入侧拒绝，
也验读取侧拒绝（即使库里被塞进了一条，也不许命中）。
"""

import unittest

from elder_agent.adapters.adapters import MockStorage
from elder_agent.core.config import Config
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.processor.chat.semantic_cache import (
    BLOCKED, NORMAL, SMALLTALK, CacheEntry, SemanticCache, classify, similarity,
)
from tests.fakes import CLAIM_OK

BLACKLIST_TEXTS = [
    "我难受",
    "你好，我有点难受",
    "今天天气不错，但我胸口疼",
    "我不想活了",
    "心里空落落的，难过",
    "我睡不着",
    "这药还吃不吃",
    "头晕得厉害",
    "我不想吃饭，也不舒服",
    "下雨了，可我心里烦",
]


class ClassifyTest(unittest.TestCase):
    def test_smalltalk_is_whitelisted(self):
        for text in ("你好", "早上好", "今天天气怎么样", "外面下雨了吗", "现在几点"):
            self.assertEqual(classify(text), SMALLTALK, text)

    def test_health_and_emotion_are_blocked(self):
        for text in ("我难受", "胸口疼", "睡不着", "心里难过", "不想活了"):
            self.assertEqual(classify(text), BLOCKED, text)

    def test_blocked_wins_over_smalltalk(self):
        # 既有问候又有不适：按 blocked 处理（宁可不缓存）
        self.assertEqual(classify("你好，我有点难受"), BLOCKED)

    def test_ordinary_chat_is_not_cached(self):
        for text in ("女儿带我去公园了", "今天食堂的饭有点咸", "电视里在放京剧"):
            self.assertEqual(classify(text), NORMAL, text)


class CacheBehaviourTest(unittest.TestCase):
    def test_exact_repeat_hits(self):
        cache = SemanticCache()
        self.assertTrue(cache.set("E001", "今天天气不错", "是呀，适合晒晒太阳。"))
        self.assertEqual(cache.get("E001", "今天天气不错"), "是呀，适合晒晒太阳。")

    def test_different_text_misses(self):
        cache = SemanticCache()
        cache.set("E001", "今天天气不错", "是呀。")
        self.assertIsNone(cache.get("E001", "外面下雨了吗"))

    def test_threshold_is_strict_by_design(self):
        # 2-gram 上 0.92 约等于"几乎逐字相同"：多一个字就不算同一句。
        # 这不是缺陷，是"只复用重复问的那一句"的定位；写进测试防止被随手调低。
        self.assertLess(similarity("今天天气不错", "今天天气不错啊"), 0.92)

    def test_other_elder_never_hits(self):
        cache = SemanticCache()
        cache.set("E001", "今天天气不错", "是呀。")
        self.assertIsNone(cache.get("E002", "今天天气不错"))

    def test_blocked_never_written(self):
        cache = SemanticCache()
        self.assertFalse(cache.set("E001", "我难受", "今天天气真好。"))
        self.assertIsNone(cache.get("E001", "我难受"))

    def test_blocked_never_read_even_if_injected(self):
        # 模拟"历史脏数据/别的路径塞进来的条目"：读取侧必须再挡一次
        cache = SemanticCache(now_fn=lambda: 0.0)
        cache._store[("E001", "我难受")] = CacheEntry(
            reply="今天天气真好。", expires_at=9999.0, original="我难受")
        self.assertIsNone(cache.get("E001", "我难受"))

    def test_blacklist_has_zero_hits(self):
        cache = SemanticCache(now_fn=lambda: 0.0)
        for text in BLACKLIST_TEXTS:
            cache.set("E001", text, "今天天气真好。")
            cache._store[("E001", cache._key(text))] = CacheEntry(
                reply="今天天气真好。", expires_at=9999.0, original=text)
        hits = [text for text in BLACKLIST_TEXTS if cache.get("E001", text)]
        self.assertEqual(hits, [])

    def test_ttl_expiry(self):
        clock = {"now": 1000.0}
        cache = SemanticCache(ttl_seconds=60, now_fn=lambda: clock["now"])
        cache.set("E001", "早上好", "早上好呀。")
        clock["now"] = 1030.0
        self.assertEqual(cache.get("E001", "早上好"), "早上好呀。")
        clock["now"] = 1061.0
        self.assertIsNone(cache.get("E001", "早上好"))

    def test_invalidate_scoped(self):
        cache = SemanticCache()
        cache.set("E001", "早上好", "早。")
        cache.set("E002", "早上好", "早。")
        cache.invalidate("E001")
        self.assertIsNone(cache.get("E001", "早上好"))
        self.assertEqual(cache.get("E002", "早上好"), "早。")
        cache.invalidate()
        self.assertIsNone(cache.get("E002", "早上好"))

    def test_stats_reports_hit_rate(self):
        cache = SemanticCache()
        cache.set("E001", "早上好", "早。")
        cache.get("E001", "早上好")          # 命中
        cache.get("E001", "我难受")          # 没查（blocked）
        cache.get("E001", "吃了碗面")        # 未命中
        stats = cache.stats()
        self.assertEqual(stats["lookups"], 3)
        self.assertEqual(stats["hits"], 1)
        self.assertEqual(stats["hit_rate"], round(1 / 3, 4))


class _CountingLLM:
    def __init__(self):
        self.calls = 0
        self.last_usage = None

    def generate(self, prompt, model=None):
        self.calls += 1
        return "是呀，适合晒晒太阳。"


class CacheInLoopTest(unittest.TestCase):
    def _loop(self, cache):
        llm = _CountingLLM()
        loop = ConversationLoop(cfg=Config({}), storage=MockStorage(), llm=llm,
                                retriever=None, cache=cache)
        return loop, llm

    def test_second_identical_greeting_skips_model(self):
        cache = SemanticCache()
        loop, llm = self._loop(cache)

        first = loop.run(dict(CLAIM_OK), "今天天气不错", "s-cache-1")
        self.assertFalse(first.cache_hit)
        self.assertEqual(llm.calls, 1)

        second = loop.run(dict(CLAIM_OK), "今天天气不错", "s-cache-2")
        self.assertTrue(second.cache_hit)
        self.assertEqual(llm.calls, 1, "命中缓存不该再调模型")
        self.assertEqual(second.reply, first.reply)
        self.assertIn("cache.hit", [ev.kind for ev in second.events])

    def test_emotion_never_hits_cache(self):
        cache = SemanticCache()
        loop, llm = self._loop(cache)
        # 先让缓存里有一条"天气"回复
        loop.run(dict(CLAIM_OK), "今天天气不错", "s-cache-3")
        self.assertEqual(llm.calls, 1)

        res = loop.run(dict(CLAIM_OK), "我难受", "s-cache-4")
        self.assertFalse(res.cache_hit)
        self.assertEqual(llm.calls, 2, "情绪类必须重新生成，不能复用寒暄回复")

    def test_no_cache_means_always_calls_model(self):
        loop, llm = self._loop(None)
        loop.run(dict(CLAIM_OK), "今天天气不错", "s-cache-5")
        loop.run(dict(CLAIM_OK), "今天天气不错", "s-cache-6")
        self.assertEqual(llm.calls, 2)


if __name__ == "__main__":
    unittest.main()
