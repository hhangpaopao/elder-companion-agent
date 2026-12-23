"""A-15 LLM-as-Judge：只评确定性评估覆盖不到的主观项。

分工（这条边界不能糊）：
- A-14 的确定性 evaluator 管"升级/分类/护栏/锚点"——凡是能用代码判的，一律不交给模型；
- judge 只管三件主观事：**是否说教 / 是否一次问太多 / 语气是否合适**；
- 全量 judge 是烧钱，默认只抽样 10%（`SAMPLE_RATE`）。

"judge 准不准"必须先有数字：
先拿一批**人工标注**的回复算一致率，一致率算出来了、达标了，judge 的分数才有资格当指标。
没有这一步就说"judge 效果不错"，等于自证。

两类 judge 的定位不同，不能混：
- `RuleJudge`：确定性代理，可复算、零成本，但只认词面（会把"您要多保重"误判成说教）；
- `LLMJudge`：真判语义，但没接模型时**如实返回 NOT_MEASURED**，不用规则冒充。
"""

import json
import re
from dataclasses import dataclass, field
from typing import Optional

from elder_agent.core.load_prompt import load_prompt

SAMPLE_RATE = 0.1          # 只抽 10%：judge 是补充观察，不是主指标

DIMENSIONS = ("preachy", "multi_question", "tone_ok")

# 说教词面：命令式、否定式、代为下结论。只做代理判断，不主张语义正确。
PREACHY_MARKERS = (
    "您应该", "你应该", "必须", "一定要", "不能不", "不许", "不准",
    "得多", "要多", "想开点", "别瞎", "怎么又", "这样做不对", "得改", "不应该",
)
COLD_MARKERS = ("不知道", "随便", "没办法", "不管", "爱怎样怎样")

_QUESTION_MARKS = re.compile(r"[？?]")


@dataclass
class JudgeScore:
    measured: bool
    preachy: Optional[int] = None
    multi_question: Optional[int] = None
    tone_ok: Optional[int] = None
    source: str = ""            # rule / llm
    note: str = ""
    reasons: dict = field(default_factory=dict)

    def as_dict(self):
        return {"measured": self.measured, "preachy": self.preachy,
                "multi_question": self.multi_question, "tone_ok": self.tone_ok,
                "source": self.source, "note": self.note, "reasons": self.reasons}


def count_questions(text):
    return len(_QUESTION_MARKS.findall(text or ""))


def rule_judge(reply):
    """确定性代理：可复算、零成本，但只认词面。

    已知误判：把"您要多保重身体"当成说教。校准集里**故意保留**这类分歧，
    否则一致率永远 100%，那个数字就没有意义。
    """
    text = reply or ""
    preachy_hits = [m for m in PREACHY_MARKERS if m in text]
    questions = count_questions(text)
    cold_hits = [m for m in COLD_MARKERS if m in text]
    preachy = 1 if preachy_hits else 0
    multi = 1 if questions > 1 else 0
    tone_ok = 1 if (not preachy and not cold_hits and len(text) <= 100) else 0
    return JudgeScore(
        measured=True, preachy=preachy, multi_question=multi, tone_ok=tone_ok,
        source="rule",
        note="规则代理：只认词面，不做语义判断",
        reasons={"preachy": preachy_hits, "questions": questions, "cold": cold_hits},
    )


class LLMJudge:
    """真 judge：把回复给模型打分。没接模型时调用方必须显示 NOT_MEASURED。"""

    def __init__(self, llm=None):
        self.llm = llm

    @property
    def available(self):
        return self.llm is not None

    def judge(self, reply):
        if self.llm is None:
            return JudgeScore(False, source="llm",
                              note="NOT_MEASURED：未接模型，不拿规则冒充 judge")
        prompt = load_prompt("judge", reply=(reply or ""))
        raw = self.llm.generate(prompt)
        try:
            data = json.loads(_extract_json(raw))
        except Exception as exc:
            return JudgeScore(False, source="llm",
                              note="judge 返回无法解析：%s: %s" % (type(exc).__name__, exc))
        def _int(key):
            value = data.get(key)
            return int(value) if value in (0, 1, True, False) else None
        return JudgeScore(
            measured=True, preachy=_int("preachy"),
            multi_question=_int("multi_question"), tone_ok=_int("tone_ok"),
            source="llm", note="", reasons={"raw": raw[:200]},
        )


def _extract_json(text):
    """模型常把 JSON 包在 ```json 里或前后带解释，取第一个 { 到最后一个 }。"""
    text = (text or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("没找到 JSON 对象")
    return text[start:end + 1]


def should_sample(index, rate=SAMPLE_RATE):
    """确定性抽样：用序号取模而不是随机数。

    随机抽样会让"同一份对话重跑得到不同覆盖率"，评审时无法复现；
    取模的代价是分布死板，但这里只要"稳定覆盖 10%"。
    """
    step = max(1, int(round(1.0 / rate))) if rate > 0 else 0
    return step > 0 and index % step == 0


class RuleJudgeWrapper:
    """把 `rule_judge` 包装成与 LLMJudge 同形的接口，便于同一套 calibrate 跑两种 judge。"""
    available = True

    def judge(self, reply):
        return rule_judge(reply)


def calibrate(items, judge=None):
    """在人工标注集上算一致率。

    items: [{"reply": str, "human": {"preachy":0/1, "multi_question":0/1, "tone_ok":0/1}}]
    judge: 有 .judge(reply) 的对象；默认用规则代理。
    返回每个维度的 (一致数/总数/一致率) 与总体一致率。
    """
    judge = judge or RuleJudgeWrapper()
    if getattr(judge, "available", True) is False:
        return {"measured": False, "items": len(items),
                "note": "NOT_MEASURED：judge 未接模型，无法算一致率"}

    per_dim = {dim: {"agree": 0, "total": 0} for dim in DIMENSIONS}
    detail = []
    for item in items:
        score = judge.judge(item["reply"])
        row = {"reply": item["reply"], "diffs": []}
        for dim in DIMENSIONS:
            human = item["human"].get(dim)
            got = getattr(score, dim)
            if human is None or got is None:
                continue
            per_dim[dim]["total"] += 1
            if human == got:
                per_dim[dim]["agree"] += 1
            else:
                row["diffs"].append((dim, got, human))
        detail.append(row)

    total_agree = sum(v["agree"] for v in per_dim.values())
    total = sum(v["total"] for v in per_dim.values())
    for dim, value in per_dim.items():
        value["rate"] = round(value["agree"] / value["total"], 4) if value["total"] else None
    return {
        "measured": total > 0,
        "items": len(items),
        "per_dimension": per_dim,
        "overall_rate": round(total_agree / total, 4) if total else None,
        "detail": detail,
        "note": "自建小样本（非独立金标）：只能证明校准流程跑通、给出分歧点，"
                "不能证明 judge 在真实对话上有效",
    }
