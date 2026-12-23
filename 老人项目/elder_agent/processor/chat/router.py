"""A-16 规则模型路由：寒暄/确认/天气走小模型，回忆/情绪/长文本走主模型。

为什么先规则、不上分类器：
误路由会直接降质量——把"我想起老伴了"丢给小模型是事故。分类器要标注数据才有资格上线，
而这批数据现在没有。规则的好处是可解释、可关闭、可回滚，代价是覆盖率有限：
先量出覆盖率，再谈要不要换分类器（有数才换，没数就换是赌）。

默认安全方向：**判不准一律走主模型**。小模型只接手三类明确低风险的输入。
危险话术不在这里判——走到 generate 说明 danger_gate 已经过了；即便过来，
情绪词表也会把它拦回主模型。

开关：`MODEL_ROUTING=0` 关闭，或 `QWEN_SMALL_MODEL` 留空（等价于只有主模型）。
两种情况下 `tier` 恒为 main、`model` 为空 → 调用方行为与未做路由前完全一致。
"""

import re
from dataclasses import dataclass

from elder_agent.memory.signals import MOOD_NEGATIVE, MOOD_POSITIVE
from elder_agent.processor.retrieval.retrieval import should_retrieve

# 确认类：只认**整句等于**这些词。不做"包含即算"——
# "我不好"里也有"好"，按包含判会把一句负面表达丢给小模型。
CONFIRMATIONS = frozenset({
    "嗯", "嗯嗯", "好", "好的", "好嘞", "行", "可以", "知道了", "明白",
    "吃了", "是的", "对", "收到", "谢谢", "晚安",
})
GREETINGS = ("你好", "早上好", "上午好", "中午好", "下午好", "晚上好", "在吗", "在不在",
             "吃了吗", "吃过了吗")
WEATHER = ("天气", "下雨", "下雪", "刮风", "多少度", "冷不冷", "热不热")

MAX_SMALL_CHARS = 40      # 超过这个长度一律主模型：长输入更容易带上下文与情绪
_TRAILING = "。！？!?，,、~～ "

_MODEL_IN_DETAIL = re.compile(r"model=([^\s]+)")


@dataclass
class RouteDecision:
    model: str      # 传给 generate 的模型名；空表示"用默认主模型"
    tier: str       # small / main
    reason: str     # 可审计的判定理由


def has_emotion(text):
    return (any(w in text for w in MOOD_POSITIVE)
            or any(w in text for w in MOOD_NEGATIVE))


def choose_model(text, main_model="", small_model="", enabled=True):
    body = (text or "").strip()
    if not enabled:
        return RouteDecision("", "main", "routing_disabled")
    if not body:
        return RouteDecision("", "main", "empty_text")
    if not small_model:
        # 没配小模型不等于出错：明确降级到主模型，并在理由里写清原因
        return RouteDecision("", "main", "small_model_unconfigured")
    if len(body) > MAX_SMALL_CHARS:
        return RouteDecision("", "main", "long_text")
    if should_retrieve(body):
        return RouteDecision("", "main", "recall_request")
    if has_emotion(body):
        return RouteDecision("", "main", "emotion")

    key = body.rstrip(_TRAILING)
    if key in CONFIRMATIONS:
        return RouteDecision(small_model, "small", "confirmation")
    if any(g in body for g in GREETINGS):
        return RouteDecision(small_model, "small", "greeting")
    if any(w in body for w in WEATHER):
        return RouteDecision(small_model, "small", "weather")
    # 兜底走主模型：宁可多花钱，也不把没把握的话交给弱模型
    return RouteDecision("", "main", "default_main")


def summarize(decisions):
    """给一批判定出分布：命中率的分母是全部判定，不是"走了小模型的那些"。"""
    total = len(decisions)
    counts = {}
    for decision in decisions:
        counts[decision.reason] = counts.get(decision.reason, 0) + 1
    small = sum(1 for d in decisions if d.tier == "small")
    return {
        "total": total,
        "small": small,
        "main": total - small,
        "small_rate": round(small / total, 4) if total else None,
        "by_reason": counts,
    }


def cost_report(events):
    """按模型聚合 token 成本（数据来自 usage 事件，不估算、不编造）。

    没有 token 数据时 `measured=False`：mock 模式或模型不返回 usage，
    这时任何"省了百分之多少"的说法都是编的。
    """
    per_model = {}
    for ev in events or []:
        if ev.kind != "usage":
            continue
        match = _MODEL_IN_DETAIL.search(ev.detail or "")
        model = match.group(1) if match else "(未标注)"
        bucket = per_model.setdefault(model, {"calls": 0, "prompt_tokens": 0,
                                              "completion_tokens": 0})
        bucket["calls"] += 1
        bucket["prompt_tokens"] += ev.prompt_tokens or 0
        bucket["completion_tokens"] += ev.completion_tokens or 0

    total_tokens = sum(b["prompt_tokens"] + b["completion_tokens"]
                       for b in per_model.values())
    return {
        "measured": total_tokens > 0,
        "per_model": per_model,
        "total_tokens": total_tokens,
        "note": "" if total_tokens else
                "未采集：事件里没有 token 用量（mock 模式或模型未返回 usage），"
                "不给百分比",
    }
