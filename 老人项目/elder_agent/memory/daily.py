"""老人日报 + 后台今日信号（D11–D12，方案 §3 功能3）。

- 日报放**后台页**供核查人看，不在老人端展示"心理分析"（避免标签化）；
- 概览卡 / 心情趋势 / 语言细节分析 / 四维度面板 / 证据条目 / 一句近期评语；
- **图由代码从结构化数据算，不由模型生成；缺数画断点（None），不画 0**；
- 今日信号逐条挂锚点 + 时间，核查人可展开锚点看原始逐字那一段；
- 内容摘要是**导航**，原文是**真相源**——摘要保留锚点，不替代原文。

边界：这里的"心情"是代码对信号类型的计数观察，不是情绪打分，更不是诊断。
"""

from dataclasses import dataclass, field

from elder_agent.memory.signals import MOOD_NEGATIVE

FOUR_DIMENSIONS = ("心情倾向", "孤独想念", "语言细节", "危险话术")


@dataclass
class DailyReport:
    elder_id: str
    date: str
    overview: dict = field(default_factory=dict)       # 心情 / 对话轮次 / 记忆调用
    mood_trend: list = field(default_factory=list)     # [{time, value|None}]，缺数=None
    language_detail: dict = field(default_factory=dict)
    four_dimensions: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)       # [{signal_id, anchor, time, origin}]
    remark: str = ""


def _on_date(signal, date):
    return (signal.source_time or "").startswith(date)


def find_origin(anchor, utterances):
    """锚点可展开原文：返回含该锚点的第一句原文；找不到返回空（不编）。"""
    return next((u for u in (utterances or []) if u and anchor in u), "")


def build_daily_report(elder_id, date, signals, utterance_map=None,
                       turn_count=0, memory_calls=0,
                       hours=tuple("%02d" % h for h in range(24))):
    """从结构化信号算日报；所有图表数据都是代码算出来的，没有模型生成环节。"""
    todays = [s for s in signals if s.elder_id == elder_id and _on_date(s, date)]
    utterance_map = utterance_map or {}

    # 四维度面板：代码计数，不下结论
    four = {d: sum(1 for s in todays if s.signal_type == d) for d in FOUR_DIMENSIONS}
    # 语言细节分析图：按锚点名分桶计数
    language = {}
    for s in todays:
        if s.signal_type == "语言细节":
            language[s.source_anchor] = language.get(s.source_anchor, 0) + 1

    # 心情趋势：按小时分桶；没有信号的小时是 None（断点），不是 0
    trend = []
    for hour in hours:
        bucket = [s for s in todays if len(s.source_time) >= 13 and s.source_time[11:13] == hour]
        trend.append({
            "time": hour,
            "value": len(bucket) if bucket else None,   # 缺数画断点，不画 0
        })

    evidence = []
    for s in todays:
        evidence.append({
            "signal_id": s.signal_id,
            "signal_type": s.signal_type,
            "content": s.content,
            "anchor": s.source_anchor,
            "time": s.source_time,
            "origin": find_origin(s.source_anchor, utterance_map.get(elder_id, [])),
        })

    mood_text = (
        "有正向表达" if four["心情倾向"] and not _has_negative(todays)
        else "有负向表达" if _has_negative(todays)
        else "今日无足够心情观察"
    )
    return DailyReport(
        elder_id=elder_id, date=date,
        overview={
            "mood": mood_text,
            "turns": turn_count,
            "memory_calls": memory_calls,
        },
        mood_trend=trend, language_detail=language, four_dimensions=four,
        evidence=evidence,
        remark="今日共记录 %d 条观察信号，仍以原文为准。" % len(todays),  # 固定模板，不用模型编
    )


def _has_negative(signals):
    # 只做代码层观察，不打分：负向词命中即"有负向表达"，不推心理状态。
    # 词表唯一真源在 signals.py——不再重复硬编码，否则扩词后这里判不出负向。
    return any(s.source_anchor in MOOD_NEGATIVE for s in signals)


def today_signals(elder_id, date, signals, utterance_map=None):
    """后台页"今日聊天信号"：逐条信号 + 锚点 + 时间 + 可展开原文。"""
    report = build_daily_report(elder_id, date, signals, utterance_map)
    return report.evidence


def content_summary(elder_id, date, signals, utterance_map=None, max_items=5):
    """内容摘要：压缩成导航段，保留每条的锚点；**摘要是导航，原文是真相源**。

    不靠模型生成结论，只做结构化拼接——避免摘要里编出原文没有的细节。
    """
    items = today_signals(elder_id, date, signals, utterance_map)[:max_items]
    if not items:
        return "今日暂无可摘要的对话信号。"
    parts = ["%s（%s，%s）" % (it["content"], it["anchor"], it["time"]) for it in items]
    return "今日摘要：" + "；".join(parts) + "。【摘要仅为导航，原文是真相源】"
