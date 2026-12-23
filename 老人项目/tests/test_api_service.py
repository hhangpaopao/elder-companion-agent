"""后端服务层验收（Java 业务层调用的 Python 内核接口）。

只测**能被代码判定**的部分：身份闸、危险话术归类、今日信号不混历史、家属视图不出锚点、
A4 事实层只放已确认。效果类（对话质量、召回准确性）无金标，不在此主张。
"""

import unittest

import elder_agent.services.demo_service as api
import elder_agent.adapters.adapters as adapters

ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
ELDER_OTHER = {"elder_id": "E002", "role": "elder", "checkin_status": "在住"}
REVIEWER = {"elder_id": "R001", "role": "reviewer", "checkin_status": "在住"}
FAMILY = {"elder_id": "F001", "role": "family", "checkin_status": "在住"}


class TestApiService(unittest.TestCase):
    def setUp(self):
        self.svc = api.DemoService()

    def test_danger_message_becomes_danger_signal_and_alert(self):
        r = self.svc.elder_send(ELDER, "活着没什么意思")
        self.assertEqual(r["status"], "escalated")
        self.assertTrue(r["alert_id"])
        types = [s["signal_type"] for s in r["signals"]]
        self.assertEqual(types, ["危险话术"])       # 不能记成"心情倾向"

    def test_dashboard_only_returns_that_day(self):
        self.svc.elder_send(ELDER, "活着没什么意思")     # 今天新增一条
        d = self.svc.reviewer_dashboard(REVIEWER, "E001")
        self.assertEqual(d["date"], d["today_signals"][0]["time"][:10])
        for s in d["today_signals"]:
            self.assertTrue(s["time"].startswith(d["date"]), s)

    def test_signal_anchor_expands_to_verbatim_origin(self):
        self.svc.elder_send(ELDER, "活着没什么意思")
        d = self.svc.reviewer_dashboard(REVIEWER, "E001")
        self.assertEqual(d["today_signals"][0]["origin"], "活着没什么意思")

    def test_mood_timeline_labels_recent_turns_without_scoring(self):
        svc = api.DemoService()
        elder = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
        svc.elder_send(elder, "我今天挺高兴的")
        svc.elder_send(elder, "我兔子死了，我有点难过")
        d = svc.reviewer_dashboard(REVIEWER, "E001")
        tl = d["mood_timeline"]
        self.assertTrue(tl)
        self.assertEqual(tl[-2]["mood"], "positive")
        self.assertEqual(tl[-1]["mood"], "negative")
        self.assertIn("text", tl[-1])          # 原话在，可点开看
        self.assertEqual(set(tl[-1]), {"time", "text", "mood"})  # 无score/无诊断字段
        # timeline 是只读投影：条数=老人发言轮次（seed 2 + 新发 2）
        self.assertEqual(len(tl), 4)

    def test_signal_confirm_then_withdraw(self):
        # seed 信号默认已确认；撤回后 dashboard 必须如实回传 false，再确认回 true
        d = self.svc.reviewer_dashboard(REVIEWER, "E001")
        sid = d["today_signals"][0]["signal_id"]
        def state_of():
            return next(s["confirmed"] for s in
                        self.svc.reviewer_dashboard(REVIEWER, "E001")["today_signals"]
                        if s["signal_id"] == sid)
        self.assertTrue(state_of())
        self.assertFalse(self.svc.reviewer_confirm_signal(REVIEWER, sid, False)["confirmed"])
        self.assertFalse(state_of())
        self.assertTrue(self.svc.reviewer_confirm_signal(REVIEWER, sid, True)["confirmed"])
        self.assertTrue(state_of())

    def test_family_view_has_no_anchor_or_verbatim(self):
        d = self.svc.family_page(FAMILY, "E001")
        self.assertEqual(d["status"], "ok")
        blob = str(d["reports"])
        self.assertNotIn("anchor", blob)
        self.assertNotIn("他走了好几年了", blob)

    def test_family_unpublished_is_generating_not_empty(self):
        d = self.svc.family_page(FAMILY, "E003")
        self.assertEqual(d["status"], "generating")

    def test_cross_elder_rejected_by_python_gate(self):
        # E002 的 token 读 E001 的数据：Python 侧越权闸也要拦（不只靠 Java）
        out = self.svc.elder_page(ELDER_OTHER, "E001")
        self.assertEqual(out["status"], "rejected")
        self.assertIn("越权", out["reason"])

    def test_draft_requires_confirmed_signals(self):
        with self.assertRaises(ValueError):
            self.svc.reviewer_draft(REVIEWER, "E002")     # E002 没有已确认信号

    def test_draft_fact_count_equals_confirmed(self):
        out = self.svc.reviewer_draft(REVIEWER, "E001")   # bootstrap 已确认 2 条
        self.assertEqual(out["report"]["confirmed_count"], 2)

    def test_elder_page_rejects_checked_out(self):
        out = self.svc.elder_page({"elder_id": "E004", "role": "elder",
                                   "checkin_status": "退住"}, "E004")
        self.assertEqual(out["status"], "rejected")


class TestDemoAdapters(unittest.TestCase):
    """演示替身要能被识别出来，不能冒充 ES/Qdrant（反方③）。"""

    def setUp(self):
        self.svc = api.DemoService()

    def test_retrieval_has_seven_steps(self):
        r = self.svc.elder_send(ELDER, "你还记得我女儿带我去公园吗")
        steps = " ".join(r["retrieval_steps"])
        for mark in ("scope:", "recall:", "rrf:", "recheck:", "rerank:off", "context:", "anchor_gate:"):
            self.assertIn(mark, steps)

    def test_retrieval_respects_elder_scope(self):
        r = self.svc.elder_send(ELDER, "你还记得我女儿带我去公园吗")
        self.assertNotIn("E002", r["retrieval_context"])

    def test_llm_reply_is_marked_placeholder(self):
        r = self.svc.elder_send(ELDER, "今天天气不错")
        self.assertIn("占位回复", r["reply"])       # 千问未接，必须自曝


if __name__ == "__main__":
    unittest.main()
