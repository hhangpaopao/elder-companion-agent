"""身份契约（方案 §2.3）：本项目只消费上游签发的 token claim，不自己签发、不自己认证。

约定写死：
- 身份字段来自 token claim：elder_id + role + checkin_status + exp；
- 禁止从 URL 参数 / 表单 / 前端传的 role 取身份——那等于让调用者自己声明权限；
- 鉴权网关不在本项目范围，本项目定义并消费 token 契约。

D1 落地：Claim 数据结构 + 从 claim 读身份 + 在住资格闸（纯函数，可断言）。
真 JWT 验签在 real 模式接网关时实现；D1 mock 模式接受明文 dict 作 claim。
"""

import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from elder_agent.schema.models import Elder


class TokenError(ValueError):
    """token 伪造/篡改/过期——身份信任根被破坏，直接拒绝（A2）。"""


def sign_token(claims, secret):
    """签发 token（**仅 mock/测试用**；真实签发是上游网关的职责，本项目不签发）。

    格式：base64url(payload JSON) + "." + HMAC-SHA256(secret, payload)。
    这里实现是为了让"篡改 token 被拒"可断言，不是本项目自己发身份。
    """
    import base64
    payload = base64.urlsafe_b64encode(
        json.dumps(claims, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return payload + "." + sig


def verify_token(token, secret, now=None):
    """验签 + 过期校验，返回 claim 字典（A2 伪造/篡改拒绝）。

    - 签名不符 → TokenError（伪造/篡改）；
    - exp 过期 → TokenError；
    - secret 为空 → TokenError（没配密钥不接受任何 token，不裸奔）。
    真实环境 secret 来自上游网关共享密钥，验签仍走这个函数。
    """
    import base64
    if not secret:
        raise TokenError("未配置 TOKEN_SECRET，拒绝所有 token（不裸奔）")
    if not isinstance(token, str) or token.count(".") != 1:
        raise TokenError("token 格式非法")
    payload, sig = token.split(".")
    expected = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise TokenError("token 签名不符（伪造或篡改）")
    try:
        padded = payload + "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise TokenError("token claim 解析失败：%s" % exc)
    if not isinstance(claims, dict):
        raise TokenError("token claim 不是对象")
    exp = claims.get("exp", 0)
    if exp and (now if now is not None else int(time.time())) >= int(exp):
        raise TokenError("token 已过期")
    return claims


@dataclass(frozen=True)
class Claim:
    elder_id: str
    role: str                 # elder / family / reviewer；与三页面对应
    checkin_status: str       # 在住 / 退住
    exp: int = 0              # Unix 秒；0 表示 mock 不校验过期

    @classmethod
    def from_mapping(cls, data):
        """从 token claim 字典构造；缺字段明确报错，不猜默认值。"""
        required = ("elder_id", "role", "checkin_status")
        missing = [k for k in required if k not in data]
        if missing:
            raise ValueError("token claim 缺字段：%s" % ", ".join(missing))
        return cls(
            elder_id=str(data["elder_id"]),
            role=str(data["role"]),
            checkin_status=str(data["checkin_status"]),
            exp=int(data.get("exp", 0)),
        )


def check_in_gate(claim, now=None):
    """在住资格闸（A1）：退住或过期 → False；否则 True。代码判定，非模型自觉。"""
    if claim.checkin_status != "在住":
        return False
    if claim.exp and (now or int(time.time())) >= claim.exp:
        return False
    return True


def can_access(claim, target_elder_id):
    """水平越权闸（A2）：elder 只能碰自己的数据；reviewer 可见全部在住老人。"""
    if claim.role == "elder":
        return claim.elder_id == target_elder_id
    if claim.role in ("reviewer", "family"):
        return True    # 页面可见范围的细粒度由后端拦截，见方案 §2.1；D1 只做身份层
    return False       # 未知角色一律拒绝


def role_from_claim(claim, requested_role=None):
    """角色只认 token claim（A2 角色参数注入防护）。

    若调用方额外传 requested_role（来自 URL/表单/前端），一律不采信：
    - 未传 → 返回 claim.role；
    - 传了且与 claim.role 不一致 → TokenError（注入攻击，不是"忽略"了事，要留痕）。
    """
    if requested_role is None:
        return claim.role
    if str(requested_role) != claim.role:
        raise TokenError("角色参数注入被拒：claim=%s，请求=%s" % (claim.role, requested_role))
    return claim.role


def require_role(claim, allowed_roles, requested_role=None):
    """校验 claim 角色在允许集合内；角色来源只能是 claim，不接受参数注入。"""
    role = role_from_claim(claim, requested_role)
    if role not in allowed_roles:
        raise TokenError("角色无权限：%s（需要 %s）" % (role, "/".join(allowed_roles)))
    return role


def elder_from_claim(claim):
    """从 claim 构造 Elder 视图——注意：身份来源只有 claim，没有第二个入口。"""
    return Elder(
        elder_id=claim.elder_id,
        name="",                 # 姓名从存储读，不进 claim（claim 只带身份与资格）
        checkin_status=claim.checkin_status,
        role=claim.role,
    )
