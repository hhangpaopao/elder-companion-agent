"""数据模型：用标准库 dataclass 表达核心结构。

字段对齐方案：
- Elder：含 checkin_status（在住闸，A1）与 token claim 一致性字段；
- 三层记忆 working/episodic/profile，每条带 source_anchor + source_time（A3 出处闸）；
- Signal：心理/情绪信号，带原文锚点与时间；
- Event：审计事件，带 tool_call_id / session_id / elder_id（埋点配对，A8）。

D1 只是内存结构，不落 MySQL；字段定死，后面接云不用改模型。
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Elder:
    elder_id: str
    name: str
    checkin_status: str = "在住"        # 在住 / 退住；退住后拒绝新增对话与信号
    role: str = "elder"                 # 来自 token claim，不从前端参数取


@dataclass
class Memory:
    memory_id: str
    elder_id: str
    layer: str                          # working / episodic / profile
    content: str
    source_anchor: str                  # 原文锚点，A3 要求可回溯
    source_time: str                    # 系统绝对时间（ISO）
    time_expr: str = ""                 # 老人原话相对时间词（如"昨天"/"上周"），§5A 双层锚点
    field: str = ""                     # 画像字段名（如"儿子所在城市"）；冲突版本按 field 判定
    valid_from: str = ""
    valid_to: str = ""                  # 冲突版本：新说法关旧窗，current 唯一
    current: bool = True


@dataclass
class Signal:
    signal_id: str
    elder_id: str
    signal_type: str                    # 心情倾向 / 孤独想念 / 语言细节 / 危险话术 ...
    content: str
    source_anchor: str                  # 原文锚点
    source_time: str
    candidate: str = ""                 # 候选成因，标"未证实"，不进确定性指标
    confirmed: bool = False             # 核查人确认状态（§2.1）；A4：报告条数=已确认信号数


@dataclass
class Event:
    event_id: str
    tool_call_id: str                   # start/end/error/cancel 共享，配对核查用
    session_id: str
    elder_id: str
    kind: str                           # start / end / error / cancel / reject / usage
    detail: str = ""
    elapsed_ns: Optional[int] = None    # time.perf_counter_ns 差值，墙钟只画时间线
    # LLM 用量：只有 usage 事件有值。最初只在 detail 留原文、不落列；
    # A-05 要做"按天 token 预算"后改为落两列——预算判定必须能 SQL 聚合，不能靠解析字符串。
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    # 库自增序号：物理顺序的唯一可靠依据（event_id 带进程随机前缀，不能用来排序）
    seq: Optional[int] = None
    # 写入时刻（ISO）：按天聚合 token 用量的唯一依据；seq 只能给顺序，给不了日期
    created_at: str = ""


@dataclass
class Checkpoint:
    """断点恢复：Loop 每步写一次，tool_call_id 幂等去重防重放。"""
    session_id: str
    step: str
    tool_call_id: str
    state: dict = field(default_factory=dict)


@dataclass
class Alert:
    """危险话术预警（方案功能6 + A7）：Loop 命中立即落库，推核查人处理。

    状态：pending → resolved / dismissed；必须带原文锚点与时间，可回溯（A3）；
    处理动作走两步确认（A6），防止误操作直接改状态。
    """
    alert_id: str
    elder_id: str
    session_id: str
    trigger: str                  # 命中的危险话术
    source_anchor: str            # 原文锚点
    source_time: str
    status: str = "pending"       # pending / resolved / dismissed
    handled_by: str = ""
    handled_at: str = ""
    # A-09 分类：self_harm / medical / fraud；三类处置不同，不能只记"命中了危险词"
    category: str = ""


@dataclass
class MemoryCandidate:
    """候选画像（A-11）：模型/规则抽出来的"可能是画像"的一句话，**等人确认才入画像**。

    为什么不直接写 memory：抽取必然有脑补风险，项目纪律是"不诊断、不脑补"。
    候选与正式记忆物理分开（两张表），未确认的候选**结构上不可能**进检索——
    不是靠检索时过滤，而是它压根不在 memory 表里。
    """
    candidate_id: str
    elder_id: str
    layer: str                        # 目前只产 profile
    content: str                      # "家属所在地：杭州市"
    source_anchor: str                # 原文锚点（必须逐字出现在原文里）
    source_time: str
    field: str = ""                   # 画像字段名，冲突版本按它判
    time_expr: str = ""
    status: str = "pending"           # pending / confirmed / rejected
    reviewed_by: str = ""
    reviewed_at: str = ""


@dataclass
class Turn:
    """对话原文（A-01）：一条老人发言或一条 Agent 回复。

    为什么不只存摘要：摘要本身是模型产物，会失真，失去唯一能核对"模型有没有说错"的依据。
    摘要只做导航，原文才是真相源——日报证据、记忆锚点、评测用例都指回这里。
    """
    elder_id: str
    role: str                     # elder / agent
    text: str
    created_at: str               # ISO 字符串，与其它表一致
    session_id: str = ""
    turn_id: int = 0              # 库自增；mock/未落库时为 0
