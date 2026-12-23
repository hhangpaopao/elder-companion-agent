"""D9–D10 心理分析验收（方案 §3 功能2 / §5A / §6D）。

只测确定性机制：锚点可回溯、信号类型、个人基线、防漂移。
**不测"信号判得对不对"**——零外金标，C 档不主张（第二轮反方①）。
"""

import unittest

from elder_agent.memory.signals import (
    BaselineState, BaselineTracker, MOOD_NEGATIVE, MOOD_POSITIVE,
    extract_signals, high_frequency_words, repeat_detail, verify_anchors,
)


def extract(text, when="2026-11-28T10:00:00"):
    return extract_signals(text, when, "E001")


class TestExtraction(unittest.TestCase):
    def test_positive_mood_anchor_is_verbatim(self):
        got = extract("昨天女儿带我去公园了，心里挺高兴的。")
        moods = [e.signal for e in got if e.signal.signal_type == "心情倾向"]
        self.assertEqual(len(moods), 1)
        self.assertEqual(moods[0].source_anchor, "挺高兴的")
        self.assertTrue(verify_anchors(got))

    def test_negative_mood(self):
        got = extract("最近晚上翻来覆去的，活着没什么意思。")
        # 规则按 marker 顺序返回首个命中，"没什么意思"在列表前，两者取一都对
        self.assertTrue(any(e.signal.source_anchor in ("没什么意思", "翻来覆去") for e in got))

    def test_common_negative_words_are_recognized(self):
        # 用户实测："我有点难过" 必须抽到负向情绪，不能只显示正向
        for text, anchor in (("我有点难过", "难过"),
                             ("养的兔子死了，心里很伤心", "伤心"),
                             ("最近一个人，觉得孤单", "孤单")):
            got = extract(text)
            moods = [e.signal for e in got if e.signal.signal_type == "心情倾向"]
            self.assertTrue(any(e.source_anchor == anchor for e in moods), text)
            self.assertTrue(verify_anchors(got), text)

    def test_dutir_words_mapped_without_cross_polarity(self):
        # 筛后 DUTIR 词已并入：正向"失落"不出现，负向"开心"不出现，正负表不重叠
        self.assertNotIn("开心", MOOD_NEGATIVE)
        self.assertFalse(set(MOOD_POSITIVE) & set(MOOD_NEGATIVE))
        self.assertIn("失落", MOOD_NEGATIVE)     # DUTIR 筛入的口语负向词
        self.assertIn("踏实", MOOD_POSITIVE)     # DUTIR 筛入的口语正向词
        got = extract("我今天挺开心的")
        self.assertEqual([e.signal.source_anchor for e in got], ["开心"])  # 不重复命中

    def test_negation_suppresses_adjacent_mood_only(self):
        # 同分句紧邻否定 → 抑制；跨分句 → 不抑制（避免"没吃饭，很难过"误伤）
        # 注意："不开心"本身是完整负向词（锚点在词内），不算否定，故用"不高兴"测
        self.assertEqual(extract("我没难过"), [])
        self.assertEqual(extract("我不高兴"), [])
        got = extract("昨天没吃饭，但我今天很难过")
        self.assertTrue(any(e.signal.source_anchor == "难过" for e in got))
        self.assertTrue(verify_anchors(got))

    def test_negated_first_occurrence_skipped_not_whole_word(self):
        # 同一词首处被否、后处未被否 → 应取后处，不整体丢掉
        got = extract("之前不高兴，现在挺高兴的")
        anchors = [e.signal.source_anchor for e in got]
        self.assertIn("挺高兴的", anchors)
        self.assertNotIn("不高兴", [a for a in anchors])  # "不"是紧邻否定，首处"高兴"被抑制

    def test_pet_loss_maps_to_loneliness_with_verbatim_anchor(self):
        got = extract("我最近发现我兔子死了，我有点难过")
        lonely = [e.signal for e in got if e.signal.signal_type == "孤独想念"]
        self.assertTrue(any(e.source_anchor == "死了" for e in lonely))
        self.assertTrue(any(e.source_anchor == "难过" for e in
                            [e.signal for e in got if e.signal.signal_type == "心情倾向"]))
        self.assertTrue(verify_anchors(got))

    def test_expanded_words_do_not_fire_on_ordinary_social(self):
        # 扩词不能误伤："带我去公园"此前为[]，新增"走了/难受"等不得命中
        self.assertEqual(extract("女儿带我去公园了"), [])
        self.assertEqual(extract("今天去超市买了点菜"), [])

    def test_loneliness_not_fired_for_ordinary_social(self):
        self.assertEqual(extract("女儿带我去公园了"), [])
        got = extract("你问我老伴啊，他走了好几年了。")
        self.assertTrue(any(e.signal.signal_type == "孤独想念" for e in got))

    def test_three_language_details(self):
        cases = ("这事儿我跟你说过，说过一回了吧",
                 "我忘了说过的事，说了又忘",
                 "那件事话到嘴边，想不起来了")
        expected = ({"我跟你说过", "说过一回了吧"}, {"忘了说过", "说了又忘"}, {"话到嘴边"})
        for text, anchors in zip(cases, expected):
            got = extract(text)
            self.assertTrue(any(e.signal.source_anchor in anchors for e in got), text)

    def test_every_signal_has_anchor_time_and_unverified_candidate(self):
        got = extract("跟你说过一回了吧，心里挺高兴的。")
        self.assertTrue(got)
        for e in got:
            self.assertTrue(e.signal.source_anchor)
            self.assertEqual(e.signal.source_time, "2026-11-28T10:00:00")
            self.assertEqual(e.signal.candidate, "未证实")
        self.assertTrue(verify_anchors(got))

    def test_no_diagnosis_words_in_content(self):
        got = extract("活着没什么意思，睡不着")
        for e in got:
            for banned in ("抑郁", "诊断", "疾病", "患者", "症"):
                self.assertNotIn(banned, e.signal.content)

    def test_anchor_verification_fails_when_not_verbatim(self):
        class Fake:
            signal = type("S", (), {"source_anchor": "原文里没有的词"})()
            origin_text = "这句话里没有那个词"
        self.assertFalse(verify_anchors([Fake()]))

    def test_signals_have_unique_ids(self):
        got = extract("心里挺高兴的，翻来覆去，话到嘴边")
        ids = [e.signal.signal_id for e in got]
        self.assertEqual(len(ids), len(set(ids)))


class TestLanguageDetails(unittest.TestCase):
    def test_repeat_detail_has_two_utterance_evidence(self):
        got = repeat_detail(
            [("上周去公园散步，挺高兴", "2026-11-20T10:00:00"),
             ("跟你说过去公园散步", "2026-11-27T10:00:00")],
            "2026-11-27T10:00:00", "E001",
        )
        self.assertIsNotNone(got)
        self.assertIn(" || ", got.origin_text)   # 两处原文证据
        self.assertTrue(verify_anchors([got]))

    def test_no_repeat_when_unrelated(self):
        got = repeat_detail(
            [("今天去公园", "t1"), ("明天想吃饭", "t2")], "t2", "E001"
        )
        self.assertIsNone(got)

    def test_high_frequency_words_are_counted_not_judged(self):
        words = high_frequency_words(
            [("吃药吃药，饭好好吃", "t1"), ("吃药了，好", "t2")], min_count=2
        )
        self.assertIn(("吃", 4), words)
        self.assertTrue(all(ch.isalpha() for ch, _ in words))   # 标点不计入高频词


class TestBaseline(unittest.TestCase):
    def test_mean_uses_personal_history(self):
        tracker = BaselineTracker(deviation=2.0)
        state = BaselineState([1, 1, 1, 2])
        self.assertAlmostEqual(state.mean, 1.25)
        anomaly, _ = tracker.update(state, 1)
        self.assertFalse(anomaly)      # 1 < 1.25*2，用个人历史判，不是统一分数线

    def test_drift_guard_seven_stable_then_ten_low(self):
        """方案 §6D：平稳7天→低落10天，第8天起触发，且基线未被带偏。"""
        tracker = BaselineTracker(deviation=2.0, long_window=7)
        state = BaselineState([])
        # 平稳 7 天：负向信号每天 1 条
        for _ in range(7):
            anomaly, state = tracker.update(state, 1)
            self.assertFalse(anomaly)
        baseline_before = state.mean
        self.assertAlmostEqual(baseline_before, 1.0)

        # 第 8 天起低落：每天 5 条负向信号
        triggered_days = []
        for day in range(8, 18):
            anomaly, state = tracker.update(state, 5)
            if anomaly:
                triggered_days.append(day)
            self.assertTrue(state.frozen)     # 异常期基线冻结

        self.assertEqual(triggered_days, list(range(8, 18)))
        self.assertAlmostEqual(state.mean, baseline_before)   # 基线没被连续低落带偏
        self.assertEqual(state.anomaly_days, 10)

    def test_recovery_unfreezes_and_keeps_baseline(self):
        tracker = BaselineTracker()
        state = BaselineState([1, 1, 1])
        _, state = tracker.update(state, 5)   # 异常，冻结
        self.assertTrue(state.frozen)
        anomaly, state = tracker.update(state, 1)   # 恢复
        self.assertFalse(anomaly)
        self.assertFalse(state.frozen)
        self.assertAlmostEqual(state.mean, 1.0)

    def test_zero_baseline_boundary_is_explicit(self):
        """边界写清：基线为 0 时任何正观测都触发（倍率阈值 0），不是 bug 是口径。"""
        tracker = BaselineTracker()
        anomaly, _ = tracker.update(BaselineState([0, 0, 0]), 1)
        self.assertTrue(anomaly)


class TestMedicationMarkers(unittest.TestCase):
    """用药遗漏只认「没吃/忘了吃」，不把「按时吃药」这类依从良好当异常。"""

    def test_omission_extracted_as_language_detail(self):
        for text, anchor in (("我忘了吃药", "忘了吃药"),
                             ("今天没吃药", "没吃药"),
                             ("药吃完了，还没去买", "药吃完了")):
            got = extract(text)
            hits = [e.signal for e in got
                    if e.signal.signal_type == "语言细节" and e.signal.source_anchor == anchor]
            self.assertTrue(hits, text)
            self.assertTrue(verify_anchors(got), text)

    def test_adherence_not_flagged(self):
        for text in ("我按时吃药了", "今天吃药了吗", "医生说要坚持吃药"):
            got = extract(text)
            self.assertFalse([e for e in got
                              if e.signal.signal_type == "语言细节" and "药" in e.signal.source_anchor],
                             text)

    def test_negated_omission_not_flagged(self):
        """「没忘吃药」不是遗漏——紧邻否定同样要抑制。"""
        got = extract("我没忘吃药")
        self.assertFalse([e for e in got
                          if e.signal.signal_type == "语言细节" and "药" in e.signal.source_anchor])


if __name__ == "__main__":
    unittest.main()
