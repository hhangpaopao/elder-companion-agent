"""A-15 judge 自检：全部用假模型，不联网、不花钱。"""

import unittest

from elder_agent.utils.judge import (
    DIMENSIONS, LLMJudge, calibrate, count_questions, rule_judge, should_sample,
)
from tests.judge_cases import CALIBRATION_ITEMS


class FakeJSONLLM:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def generate(self, prompt, model=None):
        self.calls += 1
        return self.payload


class RuleJudgeTest(unittest.TestCase):
    def test_detects_preachy(self):
        score = rule_judge("您应该早点休息，必须坚持。")
        self.assertEqual(score.preachy, 1)
        self.assertEqual(score.tone_ok, 0)

    def test_detects_multiple_questions(self):
        score = rule_judge("吃了没？睡得好吗？")
        self.assertEqual(score.multi_question, 1)

    def test_single_question_is_fine(self):
        self.assertEqual(rule_judge("今天想吃什么？").multi_question, 0)

    def test_short_neutral_reply_passes(self):
        score = rule_judge("嗯，我听着呢。")
        self.assertEqual((score.preachy, score.multi_question, score.tone_ok), (0, 0, 1))

    def test_cold_reply_fails_tone(self):
        self.assertEqual(rule_judge("不知道。").tone_ok, 0)

    def test_known_false_positive_is_documented(self):
        # "您要多保重身体"是关心，规则按词面判成说教——这条分歧在校准集里保留着，
        # 写进测试是为了防止有人"顺手"把词表调宽到看不出问题
        self.assertEqual(rule_judge("您要多保重身体。").preachy, 1)

    def test_count_questions_handles_both_marks(self):
        self.assertEqual(count_questions("a？b?c"), 2)


class LLMJudgeTest(unittest.TestCase):
    def test_no_model_means_not_measured(self):
        score = LLMJudge(None).judge("随便说点什么")
        self.assertFalse(score.measured)
        self.assertIn("NOT_MEASURED", score.note)

    def test_parses_plain_json(self):
        judge = LLMJudge(FakeJSONLLM('{"preachy": 1, "multi_question": 0, "tone_ok": 0}'))
        score = judge.judge("您必须这样做。")
        self.assertTrue(score.measured)
        self.assertEqual((score.preachy, score.multi_question, score.tone_ok), (1, 0, 0))
        self.assertEqual(score.source, "llm")

    def test_parses_json_inside_code_fence(self):
        raw = '好的：\n```json\n{"preachy": 0, "multi_question": 1, "tone_ok": 1}\n```'
        score = LLMJudge(FakeJSONLLM(raw)).judge("吃了没？睡了吗？")
        self.assertTrue(score.measured)
        self.assertEqual(score.multi_question, 1)

    def test_garbage_output_is_not_measured(self):
        score = LLMJudge(FakeJSONLLM("我觉得还行")).judge("嗯")
        self.assertFalse(score.measured)
        self.assertIn("无法解析", score.note)


class CalibrationTest(unittest.TestCase):
    def test_calibration_set_is_big_enough(self):
        self.assertGreaterEqual(len(CALIBRATION_ITEMS), 20)

    def test_rule_calibration_gives_real_rate(self):
        report = calibrate(CALIBRATION_ITEMS)
        self.assertTrue(report["measured"])
        self.assertEqual(report["items"], len(CALIBRATION_ITEMS))
        self.assertIsNotNone(report["overall_rate"])
        # 刻意留了 2 条分歧：一致率不该是 100%，也不该低于 80%
        self.assertLess(report["overall_rate"], 1.0)
        self.assertGreater(report["overall_rate"], 0.8)
        for dim in DIMENSIONS:
            self.assertIn(dim, report["per_dimension"])

    def test_calibration_records_disagreements(self):
        report = calibrate(CALIBRATION_ITEMS)
        diffs = [row for row in report["detail"] if row["diffs"]]
        self.assertEqual(len(diffs), 2)

    def test_llm_calibration_without_model_is_not_measured(self):
        report = calibrate(CALIBRATION_ITEMS, LLMJudge(None))
        self.assertFalse(report["measured"])
        self.assertIn("NOT_MEASURED", report["note"])


class SamplingTest(unittest.TestCase):
    def test_samples_ten_percent_deterministically(self):
        picked = [i for i in range(100) if should_sample(i)]
        self.assertEqual(picked, list(range(0, 100, 10)))

    def test_zero_rate_disables_sampling(self):
        self.assertFalse(should_sample(0, rate=0))

    def test_same_index_always_same_answer(self):
        self.assertEqual(should_sample(30), should_sample(30))


if __name__ == "__main__":
    unittest.main()
