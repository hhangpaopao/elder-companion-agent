"""主动关怀规划（A-10）：代码规则决定"该不该发、发什么"，不调模型。

参数（用户 2026-12-02 定，不随实现改）：
- 每 6 小时最多一次；
- 每天最多 2 次；
- 只在 8:00–20:00 内发（20:00 起不再发）；
- **错过不补发**：窗口关闭时次数还没用满，记一条 `proactive.missed`，不挪到晚上补。

为什么"该不该打扰"必须放代码而不是模型：
模型答错时既无法解释也无法断言；而这件事的判据全是确定性的——
上次发到什么时候、今天发了几次、老人今天说过话没有。三者都能从库里查。

为什么停机期间的槽位不补：
补发意味着在 21:00 突然冒出一句"早上好"。宁可承认这个槽位丢了（记 missed），
也不制造一次打扰——漏发是可观测的缺陷，误打扰是对老人的真实伤害。

边界：本模块只做"发不发"与"发什么文案"，不负责投递、不记业务状态机（那是 J-02）。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from elder_agent.core.load_prompt import load_prompt

WINDOW_START_HOUR = 8          # 含 8:00
WINDOW_END_HOUR = 20           # 不含 20:00（20:00 起不再发）
INTERVAL = timedelta(hours=6)
DAILY_MAX = 2
# 老人最近 6 小时内说过话就不再主动开口：人家正在聊，插一句"在吗"是打扰
QUIET_AFTER_CHAT = timedelta(hours=6)
ANCHOR_MAX_CHARS = 24


@dataclass
class ProactiveDecision:
    """一次规划的结果。record_kind 非空表示调用方应当落一条 event（幂等依据）。"""
    should_send: bool
    reason: str              # due / before_window / after_window / daily_limit / too_soon / recent_chat / missed_tail
    text: str = ""
    record_kind: str = ""    # proactive.sent / proactive.missed / ""


def _as_dt(value):
    """接受 datetime 或 ISO 字符串（与本项目其它时间字段一致）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:len(fmt) + 2], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def build_text(anchor=""):
    """按锚点出文案；没有锚点就用固定问候，绝不编造"上次聊过的话题"。"""
    anchor = (anchor or "").strip()
    if not anchor:
        return load_prompt("proactive_greeting").rstrip("\n")
    if len(anchor) > ANCHOR_MAX_CHARS:
        anchor = anchor[:ANCHOR_MAX_CHARS] + "…"
    return load_prompt("proactive_with_anchor", anchor=anchor).rstrip("\n")


def plan(now, sent_times=None, last_elder_turn=None, missed_recorded=False, anchor="",
         force=False):
    """返回 ProactiveDecision。所有时间均可注入，便于做 24 小时模拟断言。

    sent_times: 今天已发成功的时刻列表（来自 `proactive.sent` 事件的 created_at）
    last_elder_turn: 老人最近一次发言时间（无则 None）
    missed_recorded: 今天是否已经记过 missed（每天只记一条，避免 20:00 后每 10 分钟一条）
    force: **仅供测试按钮**。为真时跳过「每日上限 / 6 小时间隔 / 6 小时安静期」这三条
        业务判据，让核查人能连着点几次测投递与状态机。时间窗不跳过——它靠传入的
        now 满足，留着是为了让"凌晨点不动"这件事仍然可解释。生产调度器永远传 False。
    """
    current = _as_dt(now)
    if current is None:
        raise ValueError("now 无法解析为时间：%r" % (now,))
    sent = sorted(t for t in (_as_dt(x) for x in (sent_times or [])) if t is not None)

    if force:
        # 测试通道：跳过全部业务判据，连时间窗也跳（调用方已用测试 now 表达意图）。
        # 记录 kind 用 proactive.test 而不是 proactive.sent——测试发送不占每日额度、
        # 不影响 too_soon 判据，否则点两次测试按钮就把"真实还没发过"这件事污染了。
        return ProactiveDecision(True, "due_forced", text=build_text(anchor),
                                 record_kind="proactive.test")

    if current.hour < WINDOW_START_HOUR:
        return ProactiveDecision(False, "before_window")

    if current.hour >= WINDOW_END_HOUR:
        # 窗口已关：次数没用满就是有槽位错过，记一条（不补发）
        if len(sent) < DAILY_MAX and not missed_recorded:
            return ProactiveDecision(False, "missed_tail", record_kind="proactive.missed")
        return ProactiveDecision(False, "after_window")

    if len(sent) >= DAILY_MAX:
        return ProactiveDecision(False, "daily_limit")

    if sent and current - sent[-1] < INTERVAL:
        return ProactiveDecision(False, "too_soon")

    last_turn = _as_dt(last_elder_turn)
    if last_turn is not None and current - last_turn < QUIET_AFTER_CHAT:
        return ProactiveDecision(False, "recent_chat")

    return ProactiveDecision(True, "due", text=build_text(anchor),
                             record_kind="proactive.sent")
