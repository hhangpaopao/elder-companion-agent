"""A-10 主动关怀：24 小时模拟 + 幂等 + 记录失败即不发。

模拟用纯函数 `plan` 驱动（时间全注入），服务层只验"记录与持久化"这一层，
两层分开测才不会出现"因为没真睡 24 小时所以没测到"的假覆盖。
"""

import unittest

import elder_agent.adapters.adapters as adapters
import elder_agent.services.demo_service as api
from elder_agent.memory.proactive import DAILY_MAX, plan
from elder_agent.security.identity import TokenError
from tests.fakes import CLAIM_OK

REVIEWER = api.REVIEWER_CLAIM
DAY = "2026-12-02"


def simulate_day(step_minutes=30, start_sent=None, last_turn=None):
    """按固定步长跑一整天，返回 (发送时刻列表, 每次判定, 是否记了 missed)。"""
    sent, decisions, missed = list(start_sent or []), [], False
    for minutes in range(0, 24 * 60, step_minutes):
        hour, minute = divmod(minutes, 60)
        now = "%sT%02d:%02d:00" % (DAY, hour, minute)
        decision = plan(now, sent, last_turn, missed)
        decisions.append((now, decision.reason, decision.should_send))
        if decision.record_kind == "proactive.missed":
            missed = True
        if decision.should_send:
            sent.append(now)
    return sent, decisions, missed


class ProactiveRuleTest(unittest.TestCase):
    def test_day_simulation_sends_at_most_twice_in_window(self):
        sent, decisions, _ = simulate_day()
        self.assertEqual(len(sent), DAILY_MAX)
        self.assertEqual(sent, ["%sT08:00:00" % DAY, "%sT14:00:00" % DAY])
        for moment in sent:
            hour = int(moment[11:13])
            self.assertGreaterEqual(hour, 8)
            self.assertLess(hour, 20)

    def test_interval_never_shorter_than_six_hours(self):
        sent, _, _ = simulate_day(step_minutes=10)
        hours = [int(m[11:13]) + int(m[14:16]) / 60.0 for m in sent]
        for earlier, later in zip(hours, hours[1:]):
            self.assertGreaterEqual(later - earlier, 6.0)

    def test_before_eight_is_silent_and_records_nothing(self):
        decision = plan("%sT07:30:00" % DAY, [], None, False)
        self.assertFalse(decision.should_send)
        self.assertEqual(decision.reason, "before_window")
        self.assertEqual(decision.record_kind, "")

    def test_missed_slot_is_recorded_once_after_window(self):
        # 只发过 1 次就断档：20:00 起应记一条 missed，且当天只记一条
        first = plan("%sT20:00:00" % DAY, ["%sT09:00:00" % DAY], None, False)
        self.assertEqual(first.reason, "missed_tail")
        self.assertEqual(first.record_kind, "proactive.missed")
        self.assertFalse(first.should_send)

        again = plan("%sT20:10:00" % DAY, ["%sT09:00:00" % DAY], None, True)
        self.assertEqual(again.reason, "after_window")
        self.assertEqual(again.record_kind, "")

    def test_full_day_has_no_missed(self):
        _, _, missed = simulate_day()
        self.assertFalse(missed)

    def test_too_soon_within_six_hours(self):
        decision = plan("%sT10:00:00" % DAY, ["%sT09:00:00" % DAY], None, False)
        self.assertFalse(decision.should_send)
        self.assertEqual(decision.reason, "too_soon")

    def test_daily_limit(self):
        decision = plan("%sT19:00:00" % DAY,
                        ["%sT09:00:00" % DAY, "%sT15:00:00" % DAY], None, False)
        self.assertFalse(decision.should_send)
        self.assertEqual(decision.reason, "daily_limit")

    def test_recent_chat_suppresses_proactive(self):
        # 老人 1 小时前刚说过话：人家正在聊，不要插一句"在吗"
        decision = plan("%sT10:00:00" % DAY, [], "%sT09:00:00" % DAY, False)
        self.assertFalse(decision.should_send)
        self.assertEqual(decision.reason, "recent_chat")

    def test_stale_chat_does_not_suppress(self):
        decision = plan("%sT16:00:00" % DAY, [], "%sT09:00:00" % DAY, False)
        self.assertTrue(decision.should_send)

    def test_text_without_anchor_has_no_invented_topic(self):
        decision = plan("%sT09:00:00" % DAY, [], None, False, anchor="")
        self.assertTrue(decision.text)
        self.assertNotIn("您之前说过", decision.text)

    def test_text_with_anchor_quotes_it_verbatim(self):
        decision = plan("%sT09:00:00" % DAY, [], None, False, anchor="闺女上周六来看我")
        self.assertIn("闺女上周六来看我", decision.text)

    def test_bad_now_raises(self):
        with self.assertRaises(ValueError):
            plan("不是时间", [], None, False)


class ProactiveServiceTest(unittest.TestCase):
    def test_plan_records_sent_and_is_idempotent_across_restart(self):
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)

        first = svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY)
        self.assertTrue(first["should_send"])
        self.assertEqual(first["recorded"], "proactive.sent")
        self.assertEqual(first["sent_today"], 1)

        # 同一时刻再问一次：必须判 too_soon，不能重复发
        again = svc.proactive_plan(REVIEWER, "E001", "%sT09:05:00" % DAY)
        self.assertFalse(again["should_send"])
        self.assertEqual(again["reason"], "too_soon")

        # "重启"：新建服务接同一份 storage，仍然知道今天已经发过
        restarted = api.DemoService(storage=storage)
        after = restarted.proactive_plan(REVIEWER, "E001", "%sT09:30:00" % DAY)
        self.assertFalse(after["should_send"])
        self.assertEqual(after["reason"], "too_soon")

        # 6 小时后才允许第二次
        later = restarted.proactive_plan(REVIEWER, "E001", "%sT15:00:00" % DAY)
        self.assertTrue(later["should_send"])
        self.assertEqual(later["sent_today"], 2)

    def test_only_reviewer_can_plan(self):
        svc = api.DemoService()
        with self.assertRaises(TokenError):
            svc.proactive_plan(CLAIM_OK, "E001", "%sT09:00:00" % DAY)

    def test_record_failure_blocks_sending(self):
        # 记不下"已发"就不发：否则下次还判 due，必然重复打扰
        class BrokenEventStorage(adapters.MockStorage):
            def save_events(self, events):
                raise RuntimeError("库挂了")

        svc = api.DemoService(storage=BrokenEventStorage())
        with self.assertRaises(RuntimeError):
            svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY)

    def test_missed_is_recorded_in_event_table(self):
        svc = api.DemoService()
        svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY)
        res = svc.proactive_plan(REVIEWER, "E001", "%sT20:05:00" % DAY)
        self.assertEqual(res["recorded"], "proactive.missed")
        kinds = [e.kind for e in svc.storage.list_events_by_day(DAY, elder_id="E001")]
        self.assertIn("proactive.sent", kinds)
        self.assertIn("proactive.missed", kinds)

    def test_decision_event_explains_why_sent_or_not(self):
        svc = api.DemoService(storage=adapters.MockStorage())
        svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY)
        svc.proactive_plan(REVIEWER, "E001", "%sT09:05:00" % DAY)
        decisions = [e for e in svc.storage.list_events_by_day(DAY, elder_id="E001")
                     if e.kind == "proactive.decision"]
        self.assertEqual(len(decisions), 2)
        self.assertIn("reason=due", decisions[0].detail)
        self.assertIn("reason=too_soon", decisions[1].detail)
        self.assertIn("sent=1", decisions[1].detail)
        self.assertNotIn("text=", " ".join(e.detail for e in decisions))

    def test_degraded_hydrate_blocks_sending(self):
        """启动读库失败时不许硬判：不知道老人刚说过什么就别打扰他。"""
        class BrokenHydrate(adapters.MockStorage):
            def list_elders(self):
                raise RuntimeError("读库失败")

        storage = BrokenHydrate()
        svc = api.DemoService(storage=storage)
        self.assertTrue(svc.hydrate_error)          # 先确认夹具真的进入了降级态
        res = svc.proactive_plan(REVIEWER, "E001", "%sT09:00:00" % DAY)
        self.assertFalse(res["should_send"])
        self.assertEqual(res["reason"], "storage_degraded")
        self.assertIsNone(res["sent_today"])        # 不知道就报 None，不报 0
        self.assertIn("读库失败", res["degraded"])
        decisions = [e for e in storage.list_events_by_day(DAY, elder_id="E001")
                     if e.kind == "proactive.decision"]
        self.assertEqual(len(decisions), 1)
        self.assertIn("reason=storage_degraded", decisions[0].detail)
        self.assertIn("sent=unknown", decisions[0].detail)


class ProactiveDeliverTest(unittest.TestCase):
    """J-02 的"投递"：把文案真写进老人会话，而不是只记一笔任务。"""

    def test_deliver_appears_in_elder_chat(self):
        svc = api.DemoService(storage=adapters.MockStorage())
        res = svc.proactive_deliver(REVIEWER, "E001", "在呢，今天太阳不错，出来坐会儿？")
        self.assertTrue(res["delivered"])

        last = svc.messages["E001"][-1]
        self.assertEqual(last["role"], "agent")
        self.assertEqual(last["source"], "proactive")

        # 老人自己拉页面能看到这一句（不是只存在于内存里的中间变量）
        page = svc.elder_page(CLAIM_OK, "E001")
        self.assertEqual(page["status"], "ok")
        self.assertEqual(page["messages"][-1]["text"], "在呢，今天太阳不错，出来坐会儿？")

    def test_deliver_writes_only_agent_turn(self):
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        svc.proactive_deliver(REVIEWER, "E001", "该吃早饭了。")
        turns = storage.list_turns("E001")
        self.assertEqual([t.role for t in turns], ["agent"])
        self.assertEqual(turns[0].text, "该吃早饭了。")

    def test_empty_text_is_rejected(self):
        svc = api.DemoService()
        with self.assertRaises(ValueError):
            svc.proactive_deliver(REVIEWER, "E001", "   ")

    def test_only_reviewer_can_deliver(self):
        svc = api.DemoService()
        with self.assertRaises(TokenError):
            svc.proactive_deliver(CLAIM_OK, "E001", "你好")


if __name__ == "__main__":
    unittest.main()
