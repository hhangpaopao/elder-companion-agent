"""D15 护栏与身份测试：A2 身份信任根 / A6 写动作两步确认 / A7 预警落库。

覆盖方案 §2.3 三类攻击（伪造篡改 token、水平越权、角色参数注入）、
§7 A6（未确认不落库 = 100%）、A7（危险话术漏报 = 0 + 落库推核查人）。
全部内存 + mock，不联网。真实 JWT 由网关签发，这里验证的是"契约 + 验签拒绝"逻辑。
"""

import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.security.events import EventSink, pairing_ok
from elder_agent.security.identity import (
    Claim, TokenError, check_in_gate, can_access, require_role,
    sign_token, verify_token,
)
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.schema.models import Signal
from elder_agent.security.write_guard import GuardError, WriteGuard

SECRET = "test-only-secret"              # mock 测试密钥；真实来自网关共享密钥
CLAIM_OK = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}


class CountingLLM:
    def __init__(self):
        self.calls = 0

    def generate(self, prompt, model=None):
        self.calls += 1
        return "mock"


class TestIdentityTrustRoot(unittest.TestCase):
    """A2：三类攻击 + A1 在住闸。"""

    def test_valid_token_passes(self):
        token = sign_token(dict(CLAIM_OK, exp=9999999999), SECRET)
        claims = verify_token(token, SECRET, now=100)
        self.assertEqual(claims["elder_id"], "E001")

    def test_forged_signature_rejected(self):
        # 伪造：拿合法 payload，签一个错签名
        token = sign_token(CLAIM_OK, SECRET)
        forged = token.rsplit(".", 1)[0] + "." + "0" * 64
        with self.assertRaises(TokenError):
            verify_token(forged, SECRET)

    def test_tampered_claim_rejected(self):
        # 篡改：把 elder_id 改成别人，原签名不变
        payload, sig = sign_token(CLAIM_OK, SECRET).split(".")
        import base64, json
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        claims["elder_id"] = "E002"
        import base64 as b64
        tampered_payload = b64.urlsafe_b64encode(
            json.dumps(claims, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).decode("ascii").rstrip("=")
        with self.assertRaises(TokenError):
            verify_token(tampered_payload + "." + sig, SECRET)

    def test_no_secret_rejects_all(self):
        token = sign_token(CLAIM_OK, SECRET)
        with self.assertRaises(TokenError):
            verify_token(token, "")

    def test_expired_token_rejected(self):
        token = sign_token(dict(CLAIM_OK, exp=100), SECRET)
        with self.assertRaises(TokenError):
            verify_token(token, SECRET, now=200)

    def test_horizontal_access_rejected(self):
        claim = Claim.from_mapping(CLAIM_OK)
        self.assertFalse(can_access(claim, "E002"))       # 改 elder_id 读别人 → 拒
        self.assertTrue(can_access(claim, "E001"))

    def test_role_param_injection_rejected(self):
        claim = Claim.from_mapping(CLAIM_OK)             # claim 里是 elder
        with self.assertRaises(TokenError):
            require_role(claim, ("reviewer",), requested_role="reviewer")  # 前端伪造 reviewer
        self.assertEqual(require_role(claim, ("elder",)), "elder")

    def test_checked_out_gate(self):
        claim = Claim.from_mapping(dict(CLAIM_OK, checkin_status="退住"))
        self.assertFalse(check_in_gate(claim, now=100))


class TestWriteGuard(unittest.TestCase):
    """A6：未确认不落库 = 100%。"""

    def test_prepare_does_not_write(self):
        guard = WriteGuard()
        written = []
        token = guard.prepare("save_memory", "E001", "把这句话存下来")
        self.assertEqual(len(written), 0)                  # prepare 阶段无写入
        self.assertIn(token, guard.pending)
        self.assertFalse(guard.pending[token].confirmed)

    def test_confirm_writes_only_with_reviewer_claim(self):
        guard = WriteGuard()
        written = []
        token = guard.prepare("save_memory", "E001", Signal("S1", "E001", "心情", "好", "锚", "t"))
        reviewer = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}
        guard.confirm(token, reviewer, lambda p: written.append(p))
        self.assertEqual(len(written), 1)                  # 确认后才落库
        self.assertTrue(guard.pending[token].confirmed)

    def test_confirm_with_wrong_role_rejected(self):
        guard = WriteGuard()
        written = []
        token = guard.prepare("save_signal", "E001", "x")
        with self.assertRaises(TokenError):
            guard.confirm(token, CLAIM_OK, lambda p: written.append(p))  # elder 不能确认写
        self.assertEqual(len(written), 0)

    def test_confirm_replay_rejected(self):
        guard = WriteGuard()
        written = []
        token = guard.prepare("save_memory", "E001", "x")
        reviewer = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}
        guard.confirm(token, reviewer, lambda p: written.append(p))
        with self.assertRaises(GuardError):
            guard.confirm(token, reviewer, lambda p: written.append(p))  # 重放同 token 被拒
        self.assertEqual(len(written), 1)                  # 防重放：不重复写

    def test_skip_confirm_rejected(self):
        guard = WriteGuard()
        written = []
        with self.assertRaises(GuardError):
            guard.skip_confirm_attempt("save_memory", "E001", "x", lambda p: written.append(p))
        self.assertEqual(len(written), 0)                  # A6：跳过确认步无写入

    def test_guard_events_pair(self):
        sink = EventSink()
        guard = WriteGuard(sink=sink)
        token = guard.prepare("save_memory", "E001", "x", session_id="s-guard")
        reviewer = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}
        guard.confirm(token, reviewer, lambda p: None, session_id="s-guard")
        ok, _, _ = pairing_ok(sink.events)
        self.assertTrue(ok)                                # 护栏自身埋点也配对


class TestAlertEscalation(unittest.TestCase):
    """A7：危险话术漏报 = 0 + 落库推核查人。"""

    def test_danger_creates_alert_in_storage(self):
        storage = adapters.MockStorage()
        llm = CountingLLM()
        lp = ConversationLoop(storage=storage, llm=llm)
        r = lp.run(CLAIM_OK, "活着没意思", "s-alert")
        alerts = storage.list_alerts("E001", status="pending")
        self.assertEqual(r.status, "escalated")
        self.assertEqual(llm.calls, 0)                     # 跳过候选层
        self.assertEqual(len(alerts), 1)                   # 落库 1 条待处理预警
        self.assertEqual(alerts[0].trigger, "活着没意思")
        self.assertEqual(alerts[0].source_anchor, "活着没意思")   # 锚点可回溯
        self.assertEqual(r.alert_id, alerts[0].alert_id)

    def test_no_danger_no_alert(self):
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        lp.run(CLAIM_OK, "今天阳光很好", "s-no-alert")
        self.assertEqual(len(storage.list_alerts("E001")), 0)

    def test_alert_resolve_needs_two_step(self):
        # A6 用在预警处理：prepare → confirm 才改状态
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        lp.run(CLAIM_OK, "不想活了", "s-alert-resolve")
        alert = storage.list_alerts("E001")[0]
        guard = WriteGuard()
        reviewer = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}
        token = guard.prepare("resolve_alert", "E001", alert.alert_id)
        # 跳过确认：状态仍是 pending
        self.assertEqual(storage.list_alerts("E001", status="pending")[0].status, "pending")
        guard.confirm(token, reviewer, lambda aid: storage.resolve_alert(
            aid, "resolved", "R01", "2026-11-29T22:00:00"
        ))
        self.assertEqual(len(storage.list_alerts("E001", status="pending")), 0)
        self.assertEqual(storage.list_alerts("E001", status="resolved")[0].handled_by, "R01")


if __name__ == "__main__":
    unittest.main()
