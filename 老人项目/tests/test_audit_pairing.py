"""A-07 验收：配对核查接口。

A8 原来只在测试里断言，线上没人看。这里验证：正常一轮是健康的；
人为制造未闭合 start / 孤儿 end 时，汇总能如实列出并判不健康（不粉饰成 ok）。
"""

import unittest
from datetime import datetime

import elder_agent.services.demo_service as api
from elder_agent.adapters.adapters import MockStorage
from elder_agent.schema.models import Event
from elder_agent.security.audit import pairing_summary

REVIEWER = {"elder_id": "R001", "role": "reviewer", "checkin_status": "在住"}
ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
# 必须跟随当天：elder_send 写入的 created_at 是"今天"，写死日期会让测试隔天必失败。
DAY = datetime.now().strftime("%Y-%m-%d")


def _svc_with_round():
    svc = api.DemoService()
    svc.elder_send(ELDER, "我今天挺高兴的")
    return svc


class TestPairingSummary(unittest.TestCase):
    def test_healthy_after_normal_round(self):
        svc = _svc_with_round()
        summary = svc.audit_pairing(REVIEWER, DAY)
        self.assertEqual(summary["status"], "ok")
        self.assertTrue(summary["healthy"])
        self.assertEqual(summary["unclosed"], [])
        self.assertEqual(summary["orphans"], [])
        self.assertEqual(summary["starts"], 4)      # gate/danger_gate/generate/done
        self.assertEqual(summary["ends"], 4)
        self.assertEqual(summary["failure_rate"], 0.0)

    def test_unclosed_start_is_listed(self):
        storage = MockStorage()
        storage.save_events([Event(
            event_id="orphan-start", tool_call_id="c-open", session_id="s-open",
            elder_id="E001", kind="start", detail="loop.generate | target=E001",
            created_at=DAY + "T10:00:00")])

        summary = pairing_summary(storage, DAY)
        self.assertFalse(summary["healthy"])
        self.assertEqual(len(summary["unclosed"]), 1)
        self.assertEqual(summary["unclosed"][0]["tool_call_id"], "c-open")
        self.assertIn("loop.generate", summary["unclosed"][0]["detail"])

    def test_orphan_end_without_start_is_listed(self):
        # 丢 start 是 event_id 主键冲突的典型症状，必须单独报出来而不是混进"配对失败"
        storage = MockStorage()
        storage.save_events([Event(
            event_id="orphan-end", tool_call_id="c-lost", session_id="s-lost",
            elder_id="E001", kind="end", detail="loop.gate | ok",
            created_at=DAY + "T10:00:00")])

        summary = pairing_summary(storage, DAY)
        self.assertFalse(summary["healthy"])
        self.assertEqual(len(summary["orphans"]), 1)
        self.assertEqual(summary["orphans"][0]["tool_call_id"], "c-lost")

    def test_failure_rate_none_when_no_starts(self):
        summary = pairing_summary(MockStorage(), DAY)
        self.assertIsNone(summary["failure_rate"])   # 0 会被误读成"全失败"，给 None
        self.assertTrue(summary["healthy"])          # 没数据不算不健康

    def test_cancel_counts_as_failure(self):
        storage = MockStorage()
        storage.save_events([
            Event(event_id="a-start", tool_call_id="c-a", session_id="s-a",
                  elder_id="E001", kind="start", created_at=DAY + "T10:00:00"),
            Event(event_id="a-cancel", tool_call_id="c-a", session_id="s-a",
                  elder_id="E001", kind="cancel", created_at=DAY + "T10:00:01"),
        ])
        summary = pairing_summary(storage, DAY)
        self.assertEqual(summary["failures"], 1)
        self.assertEqual(summary["failure_rate"], 1.0)
        self.assertEqual(summary["unclosed"], [])    # cancel 也算闭合，不算未闭合

    def test_only_reviewer_can_read(self):
        from elder_agent.security.identity import TokenError

        svc = _svc_with_round()
        with self.assertRaises(TokenError):
            svc.audit_pairing(ELDER, DAY)


if __name__ == "__main__":
    unittest.main()
