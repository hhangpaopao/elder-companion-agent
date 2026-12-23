"""A-17 语义缓存：只缓存寒暄 / 天气 / 重复问路，情绪与健康类**永不缓存**。

为什么范围写死而不是"相似就复用"：
最坏情况是老人说"我难受"，命中上次"今天天气真好"的回复——那不是慢一点，是事故。
所以判定分三档，只有 `smalltalk` 允许进出缓存：

- blocked：情绪词、身体不适词 → 不写、不读（即使库里有同句也拒）
- smalltalk：问候、天气、时间类 → 可缓存
- normal：其余 → 不缓存（收益不明、风险不明，不做）

相似度用 2-gram Jaccard，阈值 0.92，纯代码可复算。
不用 embedding：缓存要的是"几乎同一句话"，向量相似度 0.92 对应的语义跨度太大，
"我难受"和"我不难受"在向量空间里很近，在生活里是反的。

TTL 默认 10 分钟：寒暄的时效性很短，隔一小时再回"今天天气不错"就不对劲了。
"""

import time
from dataclasses import dataclass

from elder_agent.memory.signals import MOOD_NEGATIVE, MOOD_POSITIVE

DEFAULT_THRESHOLD = 0.92
DEFAULT_TTL_SECONDS = 600

# 身体不适：任何一条命中就进 blocked（不缓存、不命中）
HEALTH_MARKERS = (
    "疼", "痛", "不舒服", "难受", "头晕", "发烧", "咳嗽", "咳得", "喘不",
    "吃药", "停药", "医院", "看病", "睡不着", "失眠", "恶心", "拉肚子",
)

# 可以缓存的类目：只收明确无信息增量的
SMALLTALK_MARKERS = (
    "你好", "早上好", "上午好", "中午好", "下午好", "晚上好", "在吗", "在不在",
    "天气", "下雨", "下雪", "刮风", "多少度", "冷不冷", "热不热",
    "几点", "星期几", "今天几号",
)

BLOCKED = "blocked"
SMALLTALK = "smalltalk"
NORMAL = "normal"

# 情绪词表之外的口语负向表达。不并进 signals 的 MOOD 词表（那里影响日报计数），
# 这里只用于"这条能不能进缓存"——判断方向永远是"更保守"。
EXTRA_BLOCKED = (
    "烦", "闷得", "心里堵", "孤独", "寂寞", "害怕", "担心", "委屈", "想哭", "心慌",
)


def _danger_patterns():
    """延迟导入危险词表：避免 cache↔loop 的循环 import，也保证只有一份真源。"""
    from elder_agent.processor.chat.loop import DANGER_PATTERNS
    return DANGER_PATTERNS


def _grams(text):
    body = "".join(ch for ch in (text or "") if not ch.isspace())
    if len(body) < 2:
        return {body} if body else set()
    return {body[i:i + 2] for i in range(len(body) - 1)}


def similarity(a, b):
    """2-gram Jaccard；空串返回 0（不把"两个空"当命中）。"""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / float(len(ga | gb))


def classify(text):
    body = (text or "").strip()
    if not body:
        return NORMAL
    # 危险话术排在最前：实际调用链里 danger_gate 已经短路，不会走到缓存，
    # 但缓存不该依赖"上游一定拦得住"来保证安全。
    if any(w in body for w in _danger_patterns()):
        return BLOCKED
    if any(w in body for w in HEALTH_MARKERS):
        return BLOCKED
    if any(w in body for w in MOOD_NEGATIVE) or any(w in body for w in MOOD_POSITIVE):
        return BLOCKED
    if any(w in body for w in EXTRA_BLOCKED):
        return BLOCKED
    if any(w in body for w in SMALLTALK_MARKERS):
        return SMALLTALK
    return NORMAL


@dataclass
class CacheEntry:
    reply: str
    expires_at: float
    original: str


class SemanticCache:
    def __init__(self, threshold=DEFAULT_THRESHOLD, ttl_seconds=DEFAULT_TTL_SECONDS,
                 now_fn=None):
        self.threshold = threshold
        self.ttl_seconds = ttl_seconds
        self._now = now_fn or time.time
        self._store = {}          # (elder_id, key) -> CacheEntry
        self.lookups = 0
        self.hits = 0

    @staticmethod
    def _key(text):
        return "".join(ch for ch in (text or "").strip() if not ch.isspace())

    def get(self, elder_id, text):
        """命中返回回复，否则 None。非 smalltalk 一律直接返回 None（连查都不查）。"""
        self.lookups += 1
        if classify(text) != SMALLTALK:
            return None
        now = self._now()
        best, best_score = None, 0.0
        for (eid, _key), entry in list(self._store.items()):
            if eid != elder_id:
                continue
            if entry.expires_at <= now:
                self._store.pop((eid, _key), None)
                continue
            score = similarity(self._key(text), _key)
            if score >= self.threshold and score > best_score:
                best, best_score = entry.reply, score
        if best is not None:
            self.hits += 1
        return best

    def set(self, elder_id, text, reply):
        """只有 smalltalk 且回复非空才写；写不进去返回 False（调用方不必在意）。"""
        if not reply or classify(text) != SMALLTALK:
            return False
        self._store[(elder_id, self._key(text))] = CacheEntry(
            reply=reply, expires_at=self._now() + self.ttl_seconds, original=text,
        )
        return True

    def invalidate(self, elder_id=None):
        """手动失效：不传 elder_id 清全部。改了回复口径/发现答错了要能立刻清。"""
        if elder_id is None:
            self._store.clear()
            return
        for key in [k for k in self._store if k[0] == elder_id]:
            self._store.pop(key, None)

    def stats(self):
        return {
            "lookups": self.lookups, "hits": self.hits,
            "hit_rate": round(self.hits / self.lookups, 4) if self.lookups else None,
            "entries": len(self._store),
            "threshold": self.threshold, "ttl_seconds": self.ttl_seconds,
        }
