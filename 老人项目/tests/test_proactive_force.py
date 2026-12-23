"""测试按钮的 force 通道：跳过业务判据、不占真实额度、不影响真实判据。

分两层测（与 test_proactive.py 一致）：
- 纯函数层：force 跳过判据，非 force 行为一字不变；
- 服务层：force 记 proactive.test 而非 proactive.sent，所以连点几次也不会污染
  「今天发过几次 / 距上次多久」这两个真实判据。
"""

import unittest

import elder_agent.services.demo_service as api
from elder_agent.memory.proactive import plan
from elder_agent.security.identity import TokenError
from tests.fakes import CLAIM_OK

REVIEWER = api.REVIEWER_CLAIM
DAY = "2026-12-03"


class ForceRuleTest(unittest.TestCase):
    """纯函数层：force 跳判据，非 force 完全不变。"""

    def test_force_sends_within_interval(self):
        sent = ["%sT09:00:00" % DAY]
        d = plan("%sT09:05:00" % DAY, sent, force=True)
        self.assertTrue(d.should_send)
        self.assertEqual(d.reason, "due_forced")
        self.assertEqual(d.record_kind, "proactive.test",
                         "测试发送必须与真实发送分开记，否则会占额度")

    def test_force_sends_after_daily_limit(self):
        sent = ["%sT08:00:00" % DAY, "%sT14:00:00" % DAY]   # 已达每日上限 2 次
        self.assertTrue(plan("%sT15:00:00" % DAY, sent, force=True).should_send)

    def test_force_ignores_quiet_period(self):
        d = plan("%sT12:00:00" % DAY,
                 last_elder_turn="%sT11:55:00" % DAY, force=True)
        self.assertTrue(d.should_send)

    def test_force_can_send_outside_window(self):
        # 这正是按钮要解决的问题：凌晨也要能触发，否则"只能一次"的观感无法排除
        self.assertTrue(plan("%sT02:00:00" % DAY, force=True).should_send)

    def test_without_force_rules_unchanged(self):
        sent = ["%sT09:00:00" % DAY]
        self.assertEqual(plan("%sT09:05:00" % DAY, sent).reason, "too_soon")
        self.assertEqual(plan("%sT02:00:00" % DAY).reason, "before_window")
        self.assertEqual(
            plan("%sT12:00:00" % DAY, last_elder_turn="%sT11:55:00" % DAY).reason,
            "recent_chat")


class ForceServiceTest(unittest.TestCase):
    """服务层：force 记 proactive.test，不占当日额度。"""

    def test_force_records_test_kind_and_not_counted(self):
        svc = api.DemoService()
        res = svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY, force=True)
        self.assertTrue(res["should_send"])
        self.assertEqual(res["recorded"], "proactive.test")
        self.assertTrue(res["forced"])
        self.assertEqual(res["sent_today"], 0, "测试发送不能计入当日额度")
        kinds = [e.kind for e in svc.storage.list_events_by_day(DAY, elder_id="E001")]
        self.assertIn("proactive.test", kinds)
        self.assertNotIn("proactive.sent", kinds)

    def test_repeated_force_always_sends(self):
        svc = api.DemoService()
        for i in range(4):
            res = svc.proactive_plan(REVIEWER, "E001", "%sT09:0%d:00" % (DAY, i), force=True)
            self.assertTrue(res["should_send"], "第 %d 次强制仍应发送" % (i + 1))

    def test_force_does_not_pollute_real_judgement(self):
        # 连点几次测试后，真实判据必须还是"今天一次都没发过"
        svc = api.DemoService()
        for i in range(3):
            svc.proactive_plan(REVIEWER, "E001", "%sT09:0%d:00" % (DAY, i), force=True)
        real = svc.proactive_plan(REVIEWER, "E001", "%sT09:10:00" % DAY)
        self.assertTrue(real["should_send"], "测试发送污染了真实判据")
        self.assertEqual(real["reason"], "due")
        self.assertEqual(real["recorded"], "proactive.sent")
        self.assertEqual(real["sent_today"], 1)

    def test_force_still_requires_reviewer(self):
        svc = api.DemoService()
        with self.assertRaises(TokenError):
            svc.proactive_plan(CLAIM_OK, "E001", "%sT09:00:00" % DAY, force=True)


if __name__ == "__main__":
    unittest.main()
