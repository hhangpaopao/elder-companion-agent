"""写动作两步确认（方案 §3 功能7 + §7 A6：未确认不落库 = 100%）。

规则写死：
- 任何写动作分两步：prepare（生成待确认项，返回 token，不落库）→ confirm（确认后才真正落库）；
- 未 confirm 直接调 apply 被拒——跳过确认步断言无写入（A6）；
- confirm 的确认者身份只能来自 claim（reviewer/本人），不接受参数注入；
- 每一步都发埋点（start/end/cancel），配对核查适用（A8）。

这是护栏层，不依赖模型"自觉"；业务代码必须把真正的写函数交给 guarded_write，
不能绕过。mock 模式用内存 pending 表，real 模式 pending 可放 Redis（带 TTL）。
"""

from contextlib import nullcontext
from dataclasses import dataclass

from elder_agent.security.events import new_call_id, emit_pair
from elder_agent.security.identity import require_role


class GuardError(RuntimeError):
    pass


@dataclass
class PendingWrite:
    token: str
    action: str                 # 写动作名（save_memory / save_signal / resolve_alert ...）
    elder_id: str
    payload: object
    confirmed: bool = False
    confirmed_by: str = ""


class WriteGuard:
    """两步写护栏。sink 用于埋点；apply_fn 由调用方在 confirm 时提供真正写函数。"""

    def __init__(self, sink=None):
        self.sink = sink
        self.pending = {}          # token -> PendingWrite
        self._seq = 0

    def _pair(self, sink, call_id, session_id, elder_id, name, detail=""):
        return nullcontext() if sink is None else emit_pair(
            sink, call_id, session_id, elder_id, name, detail=detail
        )

    def prepare(self, action, elder_id, payload, session_id="", sink=None):
        """第一步：生成待确认项，**不落库**。返回确认 token。"""
        sink = sink if sink is not None else self.sink
        cid = new_call_id("guard.prepare")
        with self._pair(sink, cid, session_id, elder_id, "guard.prepare", detail=action):
            self._seq += 1
            token = "pw-%06d" % self._seq
            self.pending[token] = PendingWrite(token, action, elder_id, payload)
            return token

    def confirm(self, token, claim_data, apply_fn, session_id="", allowed_roles=("reviewer",),
                requested_role=None, sink=None):
        """第二步：确认后落库。校验 token 存在 + 未用过 + claim 角色合法，才调 apply_fn。

        apply_fn(payload) 是真正的写函数，由业务提供；本类不自己碰存储。
        """
        sink = sink if sink is not None else self.sink
        cid = new_call_id("guard.confirm")
        with self._pair(sink, cid, session_id, "", "guard.confirm", detail="token=%s" % token):
            pw = self.pending.get(token)
            if pw is None:
                raise GuardError("确认 token 不存在（防伪造）")
            if pw.confirmed:
                raise GuardError("确认 token 已用过（A6 防重放：拒绝二次写）")
            claim = _claim_of(claim_data)
            require_role(claim, allowed_roles, requested_role=requested_role)
            apply_fn(pw.payload)             # 确认后才真正写
            pw.confirmed = True
            pw.confirmed_by = claim.elder_id
            return pw

    def skip_confirm_attempt(self, action, elder_id, payload, apply_fn, session_id=""):
        """跳过确认直接写——必须被拒（A6 反向断言：未确认不落库 = 100%）。"""
        raise GuardError("未确认不允许写动作：%s（A6：跳过确认步断言无写入）" % action)


def _claim_of(claim_data):
    from elder_agent.security.identity import Claim
    if isinstance(claim_data, Claim):
        return claim_data
    return Claim.from_mapping(claim_data)
