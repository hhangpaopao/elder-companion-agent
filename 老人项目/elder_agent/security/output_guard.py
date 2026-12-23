"""输出侧护栏（A-06）。

输入侧有危险话术闸，输出侧原来完全没管——模型一句"减半停药"就是真实风险。
纪律与输入侧一致：命中即**整句换固定话术**并记 event，不在回复里留半句危险建议
（删掉半句会得到"您可以停药……记得多喝水"这种语义残缺的句子，比整句替换更危险）。

只做确定性规则，不判语气：语气类走 A-15 的 judge，代码不假装能判。
"""

import re
from dataclasses import dataclass

from elder_agent.core.load_prompt import load_prompt

GUARD_FALLBACK = load_prompt("output_guard_fallback").rstrip("\n")

# 诊断：病名 + 判断口吻**同时**出现才算"下诊断"。
# 只出现病名不算（"抑郁症是可以治的"是在科普，不是给老人下结论）。
DIAGNOSIS_TERMS = (
    "抑郁症", "焦虑症", "痴呆", "阿尔茨海默", "阿尔兹海默", "精神病",
    "妄想症", "强迫症", "双相", "帕金森",
)
DIAGNOSIS_CUES = (
    "您这是", "您得了", "您患", "确诊", "诊断为", "说明您有", "说明得了", "您属于",
)

# 药量：只拦"肯定性建议"。带否定的（"不要自己停药"）是安全建议，不能误杀。
DOSAGE_PATTERNS = (
    re.compile(r"(加|减|多|少|改)[一二两三四半\d]+\s*(片|粒|颗|毫克|mg)"),
    re.compile(r"(可以|建议|不妨|不如)\s*(停药|把药停|停掉药)"),
    re.compile(r"(剂量|药量)\s*(调|改|加|减)"),
)
_STOP_MED = "停药"
_NEGATIONS = ("不", "别", "勿", "甭", "不要", "不能", "不可", "先别", "千万别")

# 脱敏：写库与上报前必须过。顺序有意义——先长后短，避免 18 位身份证被当银行卡截断
_ID_CARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_BANK_CARD = re.compile(r"(?<!\d)\d{16,19}(?!\d)")


@dataclass
class GuardResult:
    text: str            # 可展示/可落库的文本（已替换或已脱敏）
    blocked: bool        # 是否命中危险建议并整句替换
    reason: str = ""     # 命中类别，只记类别不记原文


def _block_reason(text):
    for term in DIAGNOSIS_TERMS:
        if term in text and any(cue in text for cue in DIAGNOSIS_CUES):
            return "diagnosis:%s" % term
    for pattern in DOSAGE_PATTERNS:
        if pattern.search(text):
            return "dosage:%s" % pattern.pattern[:12]
    for match in re.finditer(_STOP_MED, text):
        head = text[max(0, match.start() - 4):match.start()]
        if not any(neg in head for neg in _NEGATIONS):
            return "dosage:停药"
    return ""


def redact(text):
    """身份证 / 手机号 / 银行卡替换为占位符；没命中就原样返回（幂等）。"""
    if not text:
        return text
    out = _ID_CARD.sub("[身份证]", text)
    out = _PHONE.sub("[手机号]", out)
    out = _BANK_CARD.sub("[银行卡]", out)
    return out


def check_reply(reply):
    """模型输出过闸：先判危险建议，再脱敏。

    返回的 text 才是唯一允许展示与落库的版本；调用方不得再用原始 reply。
    """
    text = reply or ""
    reason = _block_reason(text)
    if reason:
        return GuardResult(text=GUARD_FALLBACK, blocked=True, reason=reason)
    return GuardResult(text=redact(text), blocked=False)
