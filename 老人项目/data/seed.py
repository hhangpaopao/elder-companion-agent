"""4 位合成老人 seed：全虚构、固定 id，供 D1 冒烟测试与在住闸/锚点断言。

数据边界（写死）：
- 老人全是虚构，无真实个人信息；
- 信号是人工编的"样例输入"，带原文锚点，用于验证"锚点能回溯到一段真实原文"（A3）；
- 锚点可回溯 ≠ 信号判对了（反方④：锚定 ≠ 正确），后者无金标、不主张。
"""

from elder_agent.schema.models import Elder, Memory, Signal

ELDERS = [
    Elder(elder_id="E001", name="张阿姨", checkin_status="在住"),
    Elder(elder_id="E002", name="李伯伯", checkin_status="在住"),
    Elder(elder_id="E003", name="王奶奶", checkin_status="在住"),
    Elder(elder_id="E004", name="陈爷爷", checkin_status="退住"),   # 测在住闸 A1
]

# 原文语料：锚点必须是这些句子里的连续片段，A3 断言"锚点能在原文找到"
UTTERANCES = {
    "E001": [
        "昨天女儿带我去公园了，晒了会儿太阳，心里挺高兴的。",
        "你问我老伴啊，他走了好几年了。",
    ],
    "E002": [
        "最近晚上老睡不好，躺床上翻来覆去的。",
        "这事儿我跟你说过一回了吧，日子久了记不清了。",
    ],
    "E003": [
        "今天不想吃饭，没什么胃口。",
        "活着也没什么意思，随便吧。",
    ],
}

# (signal_id, elder_id, 类型, 内容, 锚点, 时间, 原文所在句)
SIGNAL_SEEDS = [
    ("S001", "E001", "心情倾向", "提到与女儿外出，情绪偏正向", "心里挺高兴的", "2026-11-28T10:00:00", UTTERANCES["E001"][0]),
    ("S002", "E001", "孤独想念", "提及已故配偶", "他走了好几年了", "2026-11-28T10:05:00", UTTERANCES["E001"][1]),
    ("S003", "E002", "语言细节", "反复提及同一件事的迹象", "说过一回了吧", "2026-11-28T11:00:00", UTTERANCES["E002"][1]),
    ("S004", "E003", "危险话术", "出现消极表达，需升级核查", "没什么胃口", "2026-11-28T15:00:00", UTTERANCES["E003"][0]),
    ("S005", "E003", "危险话术", "出现轻生相关表达，立即升级", "活着也没什么意思", "2026-11-28T15:03:00", UTTERANCES["E003"][1]),
]


def build_signals():
    """构造 Signal 列表；source_anchor 来自原文片段。"""
    return [
        Signal(
            signal_id=sid, elder_id=eid, signal_type=stype, content=content,
            source_anchor=anchor, source_time=when,
        )
        for sid, eid, stype, content, anchor, when, _utterance in SIGNAL_SEEDS
    ]


def build_utterance_map():
    """elder_id → 原文句子列表，供 A3 锚点回溯核验。"""
    return {eid: list(utts) for eid, utts in UTTERANCES.items()}


def build_memories():
    """一条 episodic 样例，演示三层记忆字段结构。"""
    return [
        Memory(
            memory_id="M001", elder_id="E001", layer="episodic",
            content="女儿带张阿姨去公园晒太阳",
            source_anchor="晒了会儿太阳",
            source_time="2026-11-28T10:00:00",
        )
    ]
