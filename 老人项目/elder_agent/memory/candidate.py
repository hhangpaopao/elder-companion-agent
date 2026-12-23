"""候选画像抽取（A-11）：抽出来的"可能是画像"的话先落候选表，等人确认才进 memory。

为什么不直接写 memory：
抽取一定带脑补风险，而本项目的纪律是"不诊断、不脑补"。人工确认这一步不是流程装饰，
是把"模型的猜测"与"可写进报告的事实"分开的唯一开关。

规则为什么这么窄：
下面三条正则是**明确列出的最小确定集**（家属所在地 / 职业 / 喜好），只认带
"市/省/区/县/镇"或职业名词这类强特征的句子，宁可漏也不猜。
不做通用画像抽取——那需要模型 + 金标验证，属于本项目 C 档"效果不主张"的范围。

锚点纪律（与 A3 一致）：`source_anchor` 用正则整段匹配结果，**必然逐字出现在原文里**；
候选内容只是"字段：值"的结构化拼接，值本身来自锚点，没有再加工。
"""

import re
import uuid

from elder_agent.memory.memory import ID_CARD_RE
from elder_agent.schema.models import Memory, MemoryCandidate

# (字段名, 正则)。捕获组 1 = 字段值；整段 match 作锚点。
#
# 喜好这条为什么允许程度副词与句末语气词：
# 老人真实口语几乎不说"我喜欢京剧"，而是"我可喜欢听京剧了""我挺爱听戏的""我就爱听这个"。
# 只认"我+喜欢"会把绝大多数口语挡在外面——这不是"精确"，是漏抽。
# 放行的东西不改变"谁喜欢"这个关键事实（主语仍是 我/平时/平常/一直），
# 所以不破坏"宁漏不猜"：真正可能引入噪声的泛化"喜欢"（无主语）仍然被挡着。
_DEGREE = r"(?:可|挺|就|最|特别|非常|还|也|很|蛮|真|太)"
# 句末语气词不是爱好内容的一部分，捕获后剥掉；剥到不足 2 字就丢弃（宁可漏）。
_TAIL_PARTICLES = "了的啦啊呀呢吧哦嘛"

PROFILE_RULES = (
    ("家属所在地", re.compile(
        r"我(?:儿子|女儿|闺女|老伴|孙子|孙女)(?:现在)?(?:住在|在)"
        r"([\u4e00-\u9fa5]{2,4}(?:市|省|区|县|镇))")),
    ("职业", re.compile(
        r"我(?:以前|原来|一直)?(?:是|当)"
        r"([\u4e00-\u9fa5]{0,4}(?:老师|医生|护士|工人|会计|司机|厨师|教师))")),
    ("喜好", re.compile(
        # 老人常说的不是"我喜欢"，而是"平时喜欢""我一直爱听"；
        # 允许程度副词（可/挺/就/最/特别…）与句末语气词，不做无主语的泛化匹配。
        # `爱(?=吃|喝|听)` 用零宽断言：不消耗"吃/喝/听"，值才会是"听戏"而不是只剩"戏"。
        r"(?:我|平时|平常|一直)" + _DEGREE + r"*"
        r"(?:喜欢|爱(?=吃|喝|听))"
        r"([\u4e00-\u9fa5]{2,8}?)(?=[，。！？、；\s]|$)")),
)


def _clean_value(value):
    """剥掉句末语气词：'听京剧了' → '听京剧'。不足 2 字返回空（宁可漏，不留半截）。"""
    text = (value or "").strip()
    while text and text[-1] in _TAIL_PARTICLES:
        text = text[:-1]
    return text if len(text) >= 2 else ""


def extract_candidates(text, time_iso, elder_id, batch=None):
    """从一句话抽候选画像；同一 (field, value) 只留一条。

    含身份证号的句子直接跳过（与记忆准入同一档纪律）：候选也不该把敏感信息带进后台。
    """
    body = text or ""
    if not body.strip() or ID_CARD_RE.search(body):
        return []

    batch = batch or uuid.uuid4().hex[:6]
    seen, out = set(), []
    for field, pattern in PROFILE_RULES:
        for match in pattern.finditer(body):
            value = (match.group(1) or "").strip()
            if field == "喜好":
                # 只有喜好会把句末语气词吃进捕获组（"听京剧了"），其余两条由后缀锚定。
                value = _clean_value(value)
            if not value or (field, value) in seen:
                continue
            seen.add((field, value))
            out.append(MemoryCandidate(
                candidate_id="C-%s-%s-%d" % (elder_id, batch, len(out) + 1),
                elder_id=elder_id, layer="profile",
                content="%s：%s" % (field, value),
                source_anchor=match.group(0),
                source_time=time_iso, field=field,
            ))
    return out


def candidate_to_memory(candidate):
    """候选 → 正式记忆。memory_id 由 candidate_id 派生，重复确认不会产生两条画像。"""
    return Memory(
        memory_id="M-%s" % candidate.candidate_id,
        elder_id=candidate.elder_id, layer=candidate.layer or "profile",
        content=candidate.content, source_anchor=candidate.source_anchor,
        source_time=candidate.source_time, time_expr=candidate.time_expr,
        field=candidate.field, valid_from=candidate.source_time, current=True,
    )
