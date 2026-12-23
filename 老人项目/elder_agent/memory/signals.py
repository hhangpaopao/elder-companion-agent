"""心理分析机制（D9–D10，方案 §3 功能2 / §5A 个人基线与防漂移）。

代码层只做"基础观察 + 可回溯"，遵守方案的硬边界：
- 从对话里抽的是心情倾向 / 孤独想念 / 语言细节（反复讲、说了忘、话到嘴边想不起、高频词）；
- 每条信号带**原文锚点**（命中词本身，必是原文连续片段）+ **系统绝对时间**；
- **只做基础观察，不诊断、不打分、不下疾病结论**；候选成因标"未证实"；
- **零外金标**：本模块不报准确率、不主张"信号判对了"——多情感标签集只测静态基础情绪
  分类（D18），测不了这里的对话级时序信号（第二轮反方①三重叠加）。

基线机制（确定性可断言）：
- 个人基线：用这位老人自己的历史，不用统一分数线；
- 防漂移：短期窗口检测异常、长期窗口才更新基线；异常期冻结基线，
  防止"连续低落变成新正常"（合成 平稳7天→低落10天，第8天起触发且基线不被带偏）。
"""

import json
from dataclasses import dataclass
from pathlib import Path

from elder_agent.schema.models import Signal

# 心情倾向：代码层只做"表达了什么"的观察，不给情绪打分
# 注意：手工词在前、DUTIR 词追加在后——_hit 取首个命中，顺序变了旧断言会翻。
_HAND_POSITIVE = (
    "挺高兴的", "很高兴", "开心", "心里舒服", "晒了会儿太阳",
    "挺开心", "好开心", "真开心", "高兴", "乐呵呵", "舒坦", "心里舒坦",
    "痛快", "安心", "踏实", "放心了", "好多了",
)
_HAND_NEGATIVE = (
    "没什么意思", "没意思", "睡不着", "翻来覆去", "没胃口", "心里难受",
    "难过", "伤心", "难受", "想哭", "哭了", "心里堵", "堵得慌", "心烦",
    "烦得很", "累了", "很累", "没劲", "提不起劲", "不开心", "委屈",
    "孤单", "寂寞", "害怕", "担心",
)


def _load_dutir():
    """加载筛后的 DUTIR 口语词表；只用"命中"，不用其强度/极性（不打分边界）。

    文件缺失时静默降级为手工词表——不阻塞启动，但不假装加载成功。
    """
    path = Path(__file__).resolve().parents[2] / "data" / "dutir_emotion_words.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return tuple(data.get("positive", [])), tuple(data.get("negative", []))
    except (OSError, ValueError):
        return (), ()


_DUTIR_POS, _DUTIR_NEG = _load_dutir()
MOOD_POSITIVE = tuple(dict.fromkeys(_HAND_POSITIVE + _DUTIR_POS))
MOOD_NEGATIVE = tuple(dict.fromkeys(_HAND_NEGATIVE + _DUTIR_NEG))

# 孤独想念：明确的"想念/逝去"表达；不带"女儿来看我"这类普通社交（避免误判）
# 末段追加丧失类词：宠物/亲人离世是常见陪伴场景，归此类（不是诊断，锚点仍是原文片段）
LONELINESS = (
    "老伴啊", "他走了好几年", "想念", "想你", "就我一个人",
    "走了", "去世", "死了", "不在了",
)

# 语言细节：四类按方案原文
REPEAT_MARKERS = ("说过一回了吧", "我跟你说过", "再说一遍", "刚才说过了")
FORGOT_MARKERS = ("忘了说过", "说了又忘", "我忘了我说过")
TIP_TONGUE_MARKERS = ("话到嘴边", "想不起来了", "记不清了")
# 用药遗漏：只认"没吃/忘了吃/吃完了"这类**遗漏**表达。
# 故意不收「吃药」「按时吃药」——那是依从良好的正常话，收进来会把日常闲聊全变成待办。
MEDICATION_MARKERS = ("忘了吃药", "忘记吃药", "没吃药", "药没吃", "药吃完了",
                      "不知道吃没吃", "漏了吃药")


# 否定窗口：只识别同分句、紧邻锚点的否定，避免"没吃饭，所以很难过"被误判
NEGATIONS = ("不是", "没有", "不", "没", "别", "非")
_ADVERBS = ("很", "太", "真", "挺", "有点", "非常", "特别", "好", "蛮")
_SENTENCE_SEPS = "，。！？；,.!?;、\n"


def _negated_before(text, pos, window=20):
    """锚点前 window 字内、同一分句、紧邻（可隔程度副词）有否定词则为真。

    只做"我不难过/我没很开心"这类紧邻否定的抑制，不做跨分句推断——
    "昨天没吃饭，今天很难过"里"没"不同分句，不得抑制"难过"。
    """
    prefix = text[max(0, pos - window):pos]
    for sep in _SENTENCE_SEPS:
        idx = prefix.rfind(sep)
        if idx >= 0:
            prefix = prefix[idx + 1:]
    if not prefix:
        return False
    tail = prefix
    for adv in _ADVERBS:
        if tail.endswith(adv):
            tail = tail[:-len(adv)]
            break
    return tail.endswith(NEGATIONS)


def _hit(text, markers):
    """返回原文中未被否定的首个命中片段（锚点），全被否定则返回空串。"""
    for m in markers:
        start = 0
        while True:
            pos = text.find(m, start)
            if pos < 0:
                break
            if not _negated_before(text, pos):
                return m
            start = pos + 1
    return ""


@dataclass
class Extracted:
    """抽取结果：Signal + 命中时用的原文（供 A3 锚点回溯核验）。"""
    signal: Signal
    origin_text: str


def extract_signals(text, time_iso, elder_id, signal_seq=1):
    """从一句话抽信号。锚点=命中的原文片段，时间=系统注入（不从文本推算）。

    signal_seq 由调用方给，signal_id 才是唯一键；这里不用 hash/随机，保证可复算。
    """
    text = text or ""
    found = []
    rules = (
        ("心情倾向", MOOD_POSITIVE, "表达偏正向的词语"),
        ("心情倾向", MOOD_NEGATIVE, "表达偏负向的词语"),
        ("孤独想念", LONELINESS, "提及想念或逝去的亲人"),
        ("语言细节", REPEAT_MARKERS, "反复讲同一件事的迹象"),
        ("语言细节", FORGOT_MARKERS, "说了忘/忘了说的迹象"),
        ("语言细节", TIP_TONGUE_MARKERS, "话到嘴边想不起的迹象"),
        ("语言细节", MEDICATION_MARKERS, "用药遗漏的迹象"),
    )
    for stype, markers, desc in rules:
        anchor = _hit(text, markers)
        if anchor:
            found.append(Extracted(
                Signal(
                    signal_id="SIG-%04d" % signal_seq,
                    elder_id=elder_id, signal_type=stype,
                    content=desc, source_anchor=anchor, source_time=time_iso,
                    candidate="未证实",   # 候选成因不进确定性指标
                ),
                text,
            ))
            signal_seq += 1
    return found


def verify_anchors(extracted_list):
    """A3 锚点可回溯性：锚点必须是原文连续片段。

    只证"锚点指向的原文真实存在"，**不证这条信号该不该有、判得对不对**（反方④）。
    """
    return all(e.signal.source_anchor and e.signal.source_anchor in e.origin_text
               for e in extracted_list)


def repeat_detail(utterances, time_iso, elder_id, signal_id="SIG-RPT"):
    """跨轮语言细节：同一件事在多轮重复出现 → 一条信号带**两处锚点**（§6D）。

    utterances: [(原文, 时间), ...]；锚点用两轮共有的细节词（命中词本身）。
    """
    for i, (first, _) in enumerate(utterances):
        for later, later_time in utterances[i + 1:]:
            common = next(
                (m for m in REPEAT_MARKERS + ("公园", "睡不好", "吃药", "女儿")
                 if m in first and m in later),
                "",
            )
            if common:
                return Extracted(
                    Signal(
                        signal_id=signal_id, elder_id=elder_id, signal_type="语言细节",
                        content="跨轮重复提及同一件事", source_anchor=common,
                        source_time=later_time, candidate="未证实",
                    ),
                    first + " || " + later,
                )
    return None


def high_frequency_words(utterances, min_count=3):
    """高频词（方案语言细节之一）：纯计数，不下任何结论。

    返回 [(词, 次数)]，次数达 min_count 才列；停用词不参与。
    """
    stop = {"的", "了", "我", "你", "他", "她", "是", "在", "吧", "啊", "和", "就"}
    counts = {}
    for text, _ in utterances:
        for ch in text:
            # 只统计字词，排除标点/空格；标点计进"高频词"没有意义
            if ch not in stop and ch.isalpha():
                counts[ch] = counts.get(ch, 0) + 1
    return [(w, n) for w, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if n >= min_count]


@dataclass
class BaselineState:
    """个人基线状态：values 是长期窗口的原始观测值（如每天负向信号数）。"""
    values: list
    frozen: bool = False           # 异常期冻结：长期基线不被带偏
    anomaly_days: int = 0

    @property
    def mean(self):
        return sum(self.values) / len(self.values) if self.values else 0.0


class BaselineTracker:
    """短期检测异常 + 长期更新基线；异常期冻结（方案 §5A 基线防漂移）。"""

    def __init__(self, deviation=2.0, long_window=7):
        self.deviation = deviation    # 超过个人均值 deviation 倍视为异常（不用统一分数线）
        self.long_window = long_window

    def update(self, state, value):
        """输入个人历史 state 与今天观测 value，返回 (是否异常, 更新后的 state)。"""
        baseline = state.mean
        anomaly = bool(state.values) and value > baseline * self.deviation
        new_values = list(state.values)
        if anomaly:
            # 异常期：基线冻结，不把"连续低落"吸收成新正常
            return True, BaselineState(
                new_values, frozen=True, anomaly_days=state.anomaly_days + 1
            )
        new_values.append(value)
        return False, BaselineState(
            new_values[-self.long_window:], frozen=False, anomaly_days=0
        )
