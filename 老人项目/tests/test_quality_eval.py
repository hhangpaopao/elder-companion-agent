"""陪伴质量人工评测工作台验收。

守住的纪律：
- 人工 rubric，非模型自动指标；边界标注必须出现在每次返回；
- 空数据 measured=False、均分/一致率为 None，绝不编 0；
- 越界/缺维/未知维度分数必须被拒（ValueError）；
- 样本抽取是确定性配对，可复现；
- 角色校验：只有 reviewer 能用（family/elder 越权被拒）。
"""

import tempfile
import unittest
from pathlib import Path

from elder_agent.services.demo_service import DemoService, REVIEWER_CLAIM
from elder_agent.security.identity import TokenError
from elder_agent.utils.quality_eval import (
    BUILTIN_SAMPLES, DIMENSIONS, QualityWorkbench, builtin_cases,
    extract_samples,
)

FULL = {k: 4 for k in DIMENSIONS}


class TestRubricAndSamples(unittest.TestCase):
    def test_four_dimensions_with_anchors(self):
        wb = QualityWorkbench()
        rubric = wb.cases()["rubric"]
        self.assertEqual(len(rubric), 4)
        for k in DIMENSIONS:
            self.assertIn("label", rubric[k])
            self.assertIn("anchor", rubric[k])
            self.assertTrue(rubric[k]["anchor"])   # 锚点描述非空，保证评分者有一致理解

    def test_builtin_samples_readonly(self):
        cases = builtin_cases()
        self.assertEqual(len(cases), len(BUILTIN_SAMPLES))
        self.assertTrue(all(c["source"] == "builtin" for c in cases))
        self.assertTrue(all(c["user_text"] and c["reply_text"] for c in cases))

    def test_extract_pairs_elder_reply(self):
        msgs = [
            {"role": "elder", "text": "昨天去公园了", "time": "t1"},
            {"role": "agent", "text": "公园里人多吗", "time": "t2"},
            {"role": "elder", "text": "今天吃了没", "time": "t3"},
            {"role": "agent", "text": "吃了就好", "time": "t4"},
        ]
        out = extract_samples(msgs, "E001")
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["user_text"], "昨天去公园了")
        self.assertEqual(out[0]["reply_text"], "公园里人多吗")
        self.assertEqual(out[0]["source"], "extracted")
        self.assertTrue(all(s["elder_id"] == "E001" for s in out))

    def test_extract_ignores_unpaired(self):
        msgs = [{"role": "elder", "text": "自言自语"}]     # 没有 agent 回复
        self.assertEqual(extract_samples(msgs, "E001"), [])

    def test_extract_respects_limit(self):
        msgs = []
        for i in range(10):
            msgs.append({"role": "elder", "text": "问%d" % i})
            msgs.append({"role": "agent", "text": "答%d" % i})
        self.assertEqual(len(extract_samples(msgs, "E001", limit=3)), 3)


class TestScoreValidation(unittest.TestCase):
    def test_out_of_range_rejected(self):
        wb = QualityWorkbench()
        for bad in (0, 6, -1, 99):
            with self.assertRaises(ValueError):
                wb.submit("B01", "R001", dict(FULL, empathy=bad))

    def test_non_integer_rejected(self):
        wb = QualityWorkbench()
        for bad in (3.5, "4", True, None):
            with self.assertRaises(ValueError):
                wb.submit("B01", "R001", dict(FULL, empathy=bad))

    def test_missing_dimension_rejected(self):
        wb = QualityWorkbench()
        with self.assertRaises(ValueError):
            wb.submit("B01", "R001", {k: 4 for k in DIMENSIONS if k != "safety"})

    def test_unknown_dimension_rejected(self):
        wb = QualityWorkbench()
        with self.assertRaises(ValueError):
            wb.submit("B01", "R001", dict(FULL, charm=5))

    def test_empty_rater_rejected(self):
        wb = QualityWorkbench()
        with self.assertRaises(ValueError):
            wb.submit("B01", "   ", FULL)

    def test_unknown_sample_rejected(self):
        wb = QualityWorkbench()
        with self.assertRaises(KeyError):
            wb.submit("NOPE", "R001", FULL)

    def test_valid_boundaries_accepted(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", {k: 1 for k in DIMENSIONS})
        wb.submit("B01", "R002", {k: 5 for k in DIMENSIONS})
        self.assertEqual(wb.summary()["score_count"], 2)


class TestSummary(unittest.TestCase):
    def test_empty_summary_not_measured_no_zero(self):
        s = QualityWorkbench().summary()
        self.assertFalse(s["measured"])
        self.assertIsNone(s["per_dimension"]["empathy"]["mean"])
        self.assertFalse(s["agreement"]["measured"])
        self.assertIsNone(s["agreement"]["rate"])

    def test_means_computed(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", {k: 4 for k in DIMENSIONS})
        wb.submit("B01", "R002", {k: 2 for k in DIMENSIONS})
        s = wb.summary()
        self.assertTrue(s["measured"])
        self.assertEqual(s["score_count"], 2)
        self.assertEqual(s["rater_count"], 2)
        for k in DIMENSIONS:
            self.assertEqual(s["per_dimension"][k]["mean"], 3.0)

    def test_agreement_all_same(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", FULL)
        wb.submit("B01", "R002", FULL)
        ag = wb.summary()["agreement"]
        self.assertTrue(ag["measured"])
        self.assertEqual(ag["rate"], 1.0)

    def test_agreement_with_disagreement(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", FULL)
        wb.submit("B01", "R002", dict(FULL, empathy=2))
        ag = wb.summary()["agreement"]
        self.assertEqual(ag["comparable_samples"], 1)
        self.assertEqual(ag["rate"], 0.0)

    def test_single_rater_agreement_not_collected(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", FULL)
        ag = wb.summary()["agreement"]
        self.assertFalse(ag["measured"])       # 只有 1 人打分，不算一致率
        self.assertIsNone(ag["rate"])

    def test_rerate_latest_wins(self):
        """同一人重评以最新为准：不应把旧分当第二个评分者。"""
        wb = QualityWorkbench()
        wb.submit("B01", "R001", {k: 2 for k in DIMENSIONS})
        wb.submit("B01", "R001", {k: 5 for k in DIMENSIONS})
        wb.submit("B01", "R002", {k: 5 for k in DIMENSIONS})
        ag = wb.summary()["agreement"]
        self.assertEqual(ag["comparable_samples"], 1)
        self.assertEqual(ag["rate"], 1.0)      # 最新分与 R002 一致

    def test_boundary_always_present(self):
        wb = QualityWorkbench()
        for d in (wb.cases(), wb.summary()):
            self.assertIn("boundary", d)
            self.assertIn("人工小样本", d["boundary"])
            self.assertIn("不主张", d["boundary"])

    def test_summary_filter_by_elder(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", FULL)     # E001
        wb.submit("B03", "R001", FULL)     # E002
        self.assertEqual(wb.summary("E001")["score_count"], 1)
        self.assertEqual(wb.summary("E002")["score_count"], 1)


class TestServiceIntegration(unittest.TestCase):
    def test_service_methods_and_role_guard(self):
        svc = DemoService()
        cases = svc.quality_cases(REVIEWER_CLAIM)
        self.assertEqual(cases["count"], len(BUILTIN_SAMPLES))
        svc.quality_submit(REVIEWER_CLAIM, "B01", "R001", FULL)
        self.assertEqual(svc.quality_summary(REVIEWER_CLAIM)["score_count"], 1)

        family = {"elder_id": "E001", "role": "family", "checkin_status": "在住"}
        with self.assertRaises(TokenError):
            svc.quality_cases(family)
        with self.assertRaises(TokenError):
            svc.quality_submit(family, "B01", "R001", FULL)
        with self.assertRaises(TokenError):
            svc.quality_summary(family)

    def test_extract_via_service(self):
        svc = DemoService()
        before = svc.quality_cases(REVIEWER_CLAIM, "E001")["count"]
        after = svc.quality_cases(REVIEWER_CLAIM, "E001", extract=True)
        self.assertGreater(after["extracted_added"], 0)
        self.assertEqual(after["count"], before + after["extracted_added"])


class TestPersistenceAndComparison(unittest.TestCase):
    def test_jsonl_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "quality.jsonl"
            first = QualityWorkbench(persist_path=path)
            out = first.submit("B01", "R001", FULL, prompt_version="chat@aaa")
            self.assertEqual(out["persist_error"], "")
            self.assertEqual(out["prompt_version"], "chat@aaa")
            self.assertTrue(path.is_file())

            again = QualityWorkbench(persist_path=path)
            s = again.summary()
            self.assertEqual(s["score_count"], 1)
            self.assertEqual(s["prompt_versions"], ["chat@aaa"])
            self.assertEqual(s["storage"], "jsonl")

    def test_write_failure_is_reported_not_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            wb = QualityWorkbench(persist_path=Path(tmp))  # 目录当文件，必失败
            out = wb.submit("B01", "R001", FULL)
            self.assertTrue(out["persist_error"])
            self.assertEqual(wb.summary()["score_count"], 1)  # 内存仍收下，不静默丢

    def test_comparison_is_descriptive_not_ab(self):
        wb = QualityWorkbench()
        wb.submit("B01", "R001", {k: 4 for k in DIMENSIONS}, prompt_version="chat@old")
        wb.submit("B02", "R002", {k: 2 for k in DIMENSIONS}, prompt_version="chat@new")
        comp = wb.comparison()
        self.assertTrue(comp["measured"])
        self.assertEqual([v["prompt_version"] for v in comp["versions"]],
                         ["chat@new", "chat@old"])
        self.assertIn("不是 A/B 实验", comp["note"])

        report = wb.report_markdown()
        self.assertTrue(report["measured"])
        self.assertIn("chat@old", report["markdown"])
        self.assertIn("chat@new", report["markdown"])
        self.assertIn("人工小样本", report["markdown"])
        self.assertIn("不推断因果", report["markdown"])

    def test_empty_report_says_not_collected(self):
        report = QualityWorkbench().report_markdown()
        self.assertFalse(report["measured"])
        self.assertIn("未采集", report["markdown"])

    def test_service_report_requires_reviewer(self):
        svc = DemoService()
        self.assertIn("markdown", svc.quality_report(REVIEWER_CLAIM))
        family = {"elder_id": "E001", "role": "family", "checkin_status": "在住"}
        with self.assertRaises(TokenError):
            svc.quality_report(family)


if __name__ == "__main__":
    unittest.main()
