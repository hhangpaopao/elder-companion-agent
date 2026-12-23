"""记忆蒸馏（A-13）：把某一天的对话按规则拼成一条 episodic 记忆。

规则（写死）：只拼**老人原句**，句与句之间用"；"连接，锚点取第一句。

为什么不让模型总结：
摘要一旦由模型生成，就失去可核对性——出了问题分不清哪句是老人说的、哪句是模型补的。
拼原句最笨，但每一句都能在 `turn` 表里逐字找到，日报证据和记忆锚点指向同一处原文。
（这也是竞品 health-bot 的毛病：摘要不可审计。）

幂等：memory_id = `M-EP-{elder_id}-{day}`，同一天重复蒸馏不会产生第二条。
"""

from elder_agent.schema.models import Memory

MAX_SENTENCES = 20          # 一天最多拼 20 句，避免单条记忆无限膨胀
ELDER_ONLY = "elder"


def distill_id(elder_id, day):
    return "M-EP-%s-%s" % (elder_id, day)


def distill_day(elder_id, day, turns, max_sentences=MAX_SENTENCES):
    """返回 Memory 或 None（当天没有老人发言时返回 None，不造空记忆）。"""
    picked, first_time = [], ""
    for t in turns or []:
        if t.role != ELDER_ONLY:
            continue
        text = (t.text or "").strip()
        if not text or not (t.created_at or "").startswith(day):
            continue
        if not first_time:
            first_time = t.created_at
        picked.append(text)
        if len(picked) >= max_sentences:
            break
    if not picked:
        return None
    return Memory(
        memory_id=distill_id(elder_id, day),
        elder_id=elder_id, layer="episodic",
        content="；".join(picked),
        # 锚点=第一句原文，逐字出现在 turn 表里，出处闸可核
        source_anchor=picked[0],
        source_time=first_time or ("%sT00:00:00" % day),
        time_expr=day,
        valid_from=first_time or ("%sT00:00:00" % day),
        current=True,
    )


def already_distilled(storage, elder_id, day):
    """同一天是否已蒸馏过：按确定性 memory_id 查，不依赖调用方记状态。"""
    target = distill_id(elder_id, day)
    return any(m.memory_id == target
               for m in storage.list_memories(elder_id, layer="episodic"))
