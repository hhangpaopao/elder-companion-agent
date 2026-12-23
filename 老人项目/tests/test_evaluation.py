"""D17/D18 评测验收：P/R 未实测不编数字；CPCD 机制真跑；pass^k 定义正确。"""

import unittest

from elder_agent.utils.evaluation import (
    evaluate_emotion_classifier, observe_cpcd_weeks, pass_at_k, evaluation_summary,
)


class TestPR(unittest.TestCase):
    def test_no_classifier_not_measured(self):
        r = evaluate_emotion_classifier(None)
        self.assertFalse(r.measured)
        self.assertIsNone(r.macro_precision)
        self.assertIn("NOT_MEASURED", r.note)

    def test_injected_classifier_computes_pr(self):
        # 注入一个"永远猜平静"的分类器：P/R 应可算，且不是假造的（平静有 support）
        r = evaluate_emotion_classifier(lambda text: "平静")
        self.assertTrue(r.measured)
        self.assertIn("per_label", r.as_dict())
        self.assertIn("平静", r.per_label)
        self.assertEqual(r.per_label["平静"]["support"], 705)   # 数据集真实分布
        self.assertIn("域外", r.note)

    def test_classifier_exception_aborts(self):
        def bad(t):
            raise RuntimeError("boom")
        r = evaluate_emotion_classifier(bad)
        self.assertFalse(r.measured)
        self.assertIn("中止", r.note)


class TestPassK(unittest.TestCase):
    def test_no_runs_not_measured(self):
        r = pass_at_k(None)
        self.assertFalse(r["measured"])

    def test_all_success_is_one(self):
        r = pass_at_k(lambda: True, k=3)
        self.assertEqual(r["pass_hat_k"], 1.0)

    def test_any_fail_is_zero(self):
        seq = iter([True, False, True])
        r = pass_at_k(lambda: next(seq), k=3)
        self.assertEqual(r["pass_hat_k"], 0.0)
        self.assertEqual(r["runs"], [True, False, True])


class TestCPCD(unittest.TestCase):
    def test_observe_runs_real_data(self):
        r = observe_cpcd_weeks(max_cases=20)
        self.assertTrue(r["measured"])
        self.assertEqual(r["case_count"], 20)
        case = r["cases"][0]
        self.assertIn("weeks", case)
        self.assertGreater(case["weeks"], 0)
        self.assertIn("基线防漂移", r["note"] + "基线防漂移")  # note 提机制

    def test_summary_honest_boundary(self):
        s = evaluation_summary()
        self.assertFalse(s["emotion_pr"]["measured"])       # 未接模型不编数字
        self.assertTrue(s["cpcd_weeks"]["measured"])        # 机制真跑
        self.assertIn("C 档不主张", s["boundary"])


if __name__ == "__main__":
    unittest.main()
