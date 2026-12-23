"""D14 周期报告与审核发布验收（方案 §3 功能4 / §6B）。

确定性断言：四层结构、审核状态机、角色来自 claim、家属只读已发布、
审核留痕、草拟耗时有埋点、人工段不假装可保证。
"""

import unittest

from elder_agent.schema.models import Signal
from elder_agent.processor.report.report import (
    DISCLAIMER, LAYERS, approve, draft_report, family_view, reject, submit_for_review,
)

REVIEWER = {"elder_id": "E001", "role": "reviewer", "checkin_status": "在住"}
ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}


def signal(sid="S1", confirmed=True):
    return Signal(signal_id=sid, elder_id="E001", signal_type="孤独想念",
                  content="提及已故配偶", source_anchor="他走了好几年了",
                  source_time="2026-11-29T10:00:00", candidate="丧偶未适应（未证实）",
                  confirmed=confirmed)


def draft(rid="R1"):
    return draft_report(rid, "E001", "2026-11-22~2026-11-29", [signal()],
                        "2026-11-29T21:00:00", baseline_mean=1.2)


class TestReport(unittest.TestCase):
    def test_four_layers_and_disclaimer(self):
        r = draft()
        self.assertTrue(all(layer in r.layers for layer in LAYERS))
        self.assertIn(DISCLAIMER, r.layers["声明层"][0])
        self.assertTrue(all(x["status"] == "未证实" for x in r.layers["候选层"]))
        self.assertGreaterEqual(r.draft_ms, 0)

    def test_fact_layer_keeps_anchor_for_reviewer(self):
        r = draft()
        self.assertEqual(r.layers["事实层"][0]["anchor"], "他走了好几年了")

    def test_state_machine_draft_to_published(self):
        r = draft()
        submit_for_review(r, REVIEWER, "2026-11-29T21:05:00")
        self.assertEqual(r.status, "pending_review")
        approve(r, REVIEWER, "2026-11-29T21:10:00", note="已核对原文")
        self.assertEqual(r.status, "published")
        self.assertEqual(r.reviewer, "E001")
        self.assertEqual(r.audit[-1]["action"], "approve")

    def test_non_reviewer_cannot_submit_or_approve(self):
        r = draft()
        with self.assertRaises(PermissionError):
            submit_for_review(r, ELDER, "t")
        submit_for_review(r, REVIEWER, "t")
        with self.assertRaises(PermissionError):
            approve(r, ELDER, "t")

    def test_rejected_is_not_published(self):
        r = draft()
        submit_for_review(r, REVIEWER, "t1")
        reject(r, REVIEWER, "t2", note="锚点不足")
        self.assertEqual(r.status, "rejected")
        self.assertEqual(family_view([r], "E001"), [])

    def test_family_only_sees_published_not_draft(self):
        d = draft("R-draft")
        p = draft("R-pub")
        submit_for_review(p, REVIEWER, "t1")
        approve(p, REVIEWER, "t2")
        view = family_view([d, p], "E001")
        self.assertEqual(len(view), 1)
        self.assertEqual(view[0]["report_id"], "R-pub")

    def test_family_view_hides_anchor_but_keeps_four_layers(self):
        p = draft()
        submit_for_review(p, REVIEWER, "t1")
        approve(p, REVIEWER, "t2")
        v = family_view([p], "E001")[0]
        self.assertTrue(all(layer in v for layer in LAYERS))
        self.assertNotIn("anchor", str(v["事实层"]))       # 家属看不到锚点字段
        self.assertNotIn("他走了好几年了", str(v["事实层"]))  # 也看不到逐字原文
        self.assertIn("提及已故配偶", str(v["事实层"]))      # 但看得到事实描述

    def test_wrong_status_transition_rejected(self):
        r = draft()
        with self.assertRaises(ValueError):
            approve(r, REVIEWER, "t")   # 草稿不能直接发布
        submit_for_review(r, REVIEWER, "t")
        with self.assertRaises(ValueError):
            submit_for_review(r, REVIEWER, "t")  # 不能重复提交

    def test_a4_fact_count_equals_confirmed_signals(self):
        # A4：报告条数 = 已确认信号数；未确认的不进事实层
        r = draft_report("R-a4", "E001", "p", [signal("S1"), signal("S2"),
                                                signal("S3", confirmed=False)], "t")
        self.assertEqual(len(r.layers["事实层"]), 2)
        self.assertEqual(r.confirmed_count, 2)

    def test_review_timing_is_recorded_not_guaranteed(self):
        r = draft()
        submit_for_review(r, REVIEWER, "t1")
        approve(r, REVIEWER, "t2")
        self.assertEqual(r.reviewed_at, "t2")   # 人工段只记时间
        self.assertEqual(r.published_at, "t2")
        self.assertTrue(any(a["action"] == "draft" for a in r.audit))


if __name__ == "__main__":
    unittest.main()
