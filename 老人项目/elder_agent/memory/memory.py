"""D5–D6 关系型记忆机制（方案 §5A）。

四项确定性机制，全部代码层可断言，不靠模型自觉：
1. 记忆准入：寒暄 / 敏感（身份证号等）/ 重复 → 不写长期记忆，落拒绝事件；
2. 冲突与版本：画像按 field 判定冲突，新说法 current=True，旧说法关窗（current=False + valid_to）；
3. 遗忘的诚实：召回不到 → 返回固定模板"记不起来，您再说一次"，禁止模型补细节；
4. 时间双层锚点：source_time（系统绝对）+ time_expr（老人原话相对词）都保留。

边界（写死）：这里只做准入与版本的**代码规则**，不做画像字段抽取、不做语义去重——
抽取要靠模型、无金标验证，属于 D9+ 且效果层不主张；本模块处理的是"给定结构化 Memory 后
该不该写、怎么写"的确定性部分。
"""

import re
from dataclasses import dataclass

from elder_agent.schema.models import Memory

# 寒暄/无信息量：命中即不写长期（最小可断言集，明确列出，不搞"模型觉得没用"）
PLEASANTRIES = ("今天天气不错", "天气不错", "你好", "在吗", "谢谢", "好的", "嗯嗯", "早安", "晚安")

# 敏感信息：身份证号（18 位，末位可 X）；命中即拒绝写入长期记忆
# 注意：不能用 \b 词边界——中文不是单词字符，\b 在"号是110..."旁不成立（实测漏检）。
# 改用数字前后瞻：前后不是数字即视为独立号码。
ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

HONEST_FORGET_TEMPLATE = "我记不起来了，您再说一次好吗？"


@dataclass
class Admission:
    allowed: bool
    reason: str = ""


def admit(memory, existing):
    """记忆准入（代码层）：返回 Admission。existing 是同 elder 的已有 Memory 列表。"""
    text = memory.content or ""
    if any(p in text for p in PLEASANTRIES):
        return Admission(False, "寒暄/无信息量，不写长期")
    if ID_CARD_RE.search(text):
        return Admission(False, "含敏感信息（身份证号），不写长期")
    if any(m.content == text for m in existing):
        return Admission(False, "重复内容，不写长期")
    return Admission(True, "准入通过")


def upsert_profile(store, new_memory, valid_to_time):
    """冲突版本写入：画像层按 field 判定冲突；旧版本关窗，新版本 current=True。

    返回 (关闭的旧版本数, 新版本 memory_id)。valid_to_time 是旧版本关窗时间（ISO 字符串）。
    """
    if new_memory.layer != "profile" or not new_memory.field:
        store.save_memory(new_memory)
        return 0, new_memory.memory_id
    existing = store.list_memories(new_memory.elder_id, layer="profile")
    conflicts = [
        m for m in existing
        if m.current and m.field == new_memory.field and m.memory_id != new_memory.memory_id
    ]
    for old in conflicts:
        store.close_memory_version(old.memory_id, valid_to_time)
    store.save_memory(new_memory)
    return len(conflicts), new_memory.memory_id


def current_profile(store, elder_id, field=None):
    """读当前有效的画像：current=True；按 field 过滤时返回该字段最新一条。"""
    items = store.list_memories(elder_id, layer="profile")
    items = [m for m in items if m.current]
    if field is not None:
        items = [m for m in items if m.field == field]
    return items


def recall_or_honest(results):
    """召回为空 → 固定遗忘模板；非空原样返回（不做模型补写）。"""
    if not results:
        return HONEST_FORGET_TEMPLATE
    return results


def time_anchor(memory, expr, absolute_time):
    """时间双层锚点：把原话相对词与系统绝对时间写入同一条记忆（返回新 Memory）。"""
    return Memory(
        memory_id=memory.memory_id, elder_id=memory.elder_id, layer=memory.layer,
        content=memory.content, source_anchor=memory.source_anchor,
        source_time=absolute_time, time_expr=expr, field=memory.field,
        valid_from=memory.valid_from, valid_to=memory.valid_to, current=memory.current,
    )
