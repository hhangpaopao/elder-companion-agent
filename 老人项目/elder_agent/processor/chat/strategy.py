"""陪伴 prompt 策略选择器（prompt 层，零新依赖）。

只决定本轮用哪套 prompt，不产出情绪标签/分数：
- vent     倾诉/想念/负向表达 → 先听懂、后安慰，不急着建议；
- advice   明确问办法          → 三段都走，末段只给最小可逆做法；
- soft_ack 嘴上说没事、话里有负向线索 → 轻承认，不戳破；
- chitchat 默认日常陪聊。

这里的词表只用于挑选 prompt 变体，**不是**情绪分析结果；
结构化标签仍走 memory/signals.py（第二部分），两边不混。
"""

from dataclasses import dataclass

# 只用于路由 prompt，故意不做全量词表；别把它当情绪判据。
_VENT_HINTS = (
    "没意思", "没劲", "睡不着", "翻来覆去", "没胃口", "心里难受",
    "心里很难受", "很难受", "很难过", "难过", "伤心", "想哭", "心里堵",
    "堵得慌", "心烦", "烦得很", "累了", "很累",
    "委屈", "孤单", "寂寞", "害怕", "担心", "想你", "想念", "老伴啊",
    "他走了", "去世", "不在了", "说了又忘", "说过一回了吧", "话到嘴边",
)
_ADVICE_HINTS = (
    "怎么办", "该不该", "能不能", "可不可以", "怎么弄", "怎么办理",
    "帮我想想", "出个主意", "有什么办法",
)
_DENIAL_HINTS = (
    "我没事", "没事的", "没事儿", "不碍事", "挺好的", "挺好", "都挺好",
    "别担心", "不用了", "不用你管",
)


@dataclass(frozen=True)
class Strategy:
    """选中的 prompt 变体：名字用于观测/断言，prompt_name 给 load_prompt。"""
    name: str
    prompt_name: str
    reason: str


def _hit(text, hints):
    """返回首个未紧跟在“不/没/别”后的命中词；没有就返回空串。

    只防“我不难过”这类紧邻否定被误路由，不做跨分句推断——
    这里是选 prompt，不是情绪判断，别把边界吹大了。
    """
    for hint in hints:
        pos = text.find(hint)
        while pos >= 0:
            if not text[max(0, pos - 1):pos].endswith(("不", "没", "别")):
                return hint
            pos = text.find(hint, pos + 1)
    return ""


def choose_strategy(user_text):
    """按输入挑一套 prompt。顺序固定：软承认 → 问办法 → 倾诉 → 闲聊。"""
    text = user_text or ""
    if _hit(text, _DENIAL_HINTS) and _hit(text, _VENT_HINTS):
        return Strategy("soft_ack", "strategy_soft_ack", "嘴上说没事，话里有负向线索")
    if _hit(text, _ADVICE_HINTS):
        return Strategy("advice", "strategy_advice", "明确问办法")
    if _hit(text, _VENT_HINTS):
        return Strategy("vent", "strategy_vent", "倾诉或想念线索")
    return Strategy("chitchat", "strategy_chitchat", "日常闲聊")
