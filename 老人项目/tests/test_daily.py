"""D11–D12 日报与今日信号验收（方案 §3 功能3）。

确定性断言：图由代码算、缺数=None 不画 0、锚点可展开原文、
摘要是导航原文是真相源、日报不下诊断。
"""

import unittest

from elder_agent.memory.daily import (
    FOUR_DIMENSIONS, build_daily_report, content_summary, find_origin, today_signals,
)
from elder_agent.schema.models import Signal


def sig(sid, stype, anchor, when, elder="E001"):
    return Signal(signal_id=sid, elder_id=elder, signal_type=stype,
                  content="观察：%s" % anchor, source_anchor=anchor, source_time=when)


UTTERANCES = {"E001": ["昨天女儿带我去公园了，心里挺高兴的。", "老伴啊，他走了好几年了。"]}


class TestDaily(unittest.TestCase):
    def test_four_dimensions_and_overview_from_structure(self):
        signals = [
            sig("S1", "心情倾向", "挺高兴的", "2026-11-28T10:05:00"),
            sig("S2", "孤独想念", "老伴啊", "2026-11-28T12:10:00"),
            sig("S3", "语言细节", "说过一回了吧", "2026-11-28T18:30:00"),
        ]
        r = build_daily_report("E001", "2026-11-28", signals, UTTERANCES,
                               turn_count=12, memory_calls=3)
        self.assertTrue(all(d in r.four_dimensions for d in FOUR_DIMENSIONS))
        self.assertEqual(r.four_dimensions["心情倾向"], 1)
        self.assertEqual(r.overview["turns"], 12)
        self.assertEqual(r.overview["memory_calls"], 3)
        self.assertIn("正向", r.overview["mood"])

    def test_missing_hours_are_none_not_zero_and_present_hours_counted(self):
        signals = [sig("S1", "心情倾向", "挺高兴的", "2026-11-28T10:05:00")]
        r = build_daily_report("E001", "2026-11-28", signals, UTTERANCES)
        values = [p["value"] for p in r.mood_trend]
        self.assertIn(None, values)          # 缺数的小时是断点
        self.assertFalse(any(v == 0 for v in values))  # 不是画 0
        self.assertEqual(r.mood_trend[10]["value"], 1)  # 有数据的小时要算进去（不能全画断点）

    def test_evidence_can_expand_to_original_utterance(self):
        signals = [sig("S1", "心情倾向", "挺高兴的", "2026-11-28T10:05:00")]
        items = today_signals("E001", "2026-11-28", signals, UTTERANCES)
        self.assertEqual(len(items), 1)
        self.assertIn("心里挺高兴的", items[0]["origin"])  # 展开到逐字原文那一句

    def test_evidence_missing_origin_stays_empty_not_fabricated(self):
        items = today_signals("E001", "2026-11-28",
                              [sig("S1", "心情倾向", "原文没有", "2026-11-28T10:00:00")],
                              UTTERANCES)
        self.assertEqual(items[0]["origin"], "")   # 找不到就不编

    def test_find_origin_basic(self):
        self.assertEqual(find_origin("老伴啊", UTTERANCES["E001"]), UTTERANCES["E001"][1])
        self.assertEqual(find_origin("不存在", UTTERANCES["E001"]), "")

    def test_summary_is_navigation_keeps_anchors(self):
        signals = [sig("S1", "心情倾向", "挺高兴的", "2026-11-28T10:05:00")]
        s = content_summary("E001", "2026-11-28", signals, UTTERANCES)
        self.assertIn("挺高兴的", s)                  # 摘要保留锚点
        self.assertIn("原文是真相源", s)

    def test_summary_empty_is_explicit(self):
        s = content_summary("E001", "2026-11-28", [], UTTERANCES)
        self.assertIn("暂无", s)

    def test_other_elder_and_date_excluded(self):
        signals = [sig("S1", "心情倾向", "挺高兴的", "2026-11-28T10:05:00"),
                   sig("S2", "心情倾向", "挺高兴的", "2026-11-28T10:06:00", elder="E002"),
                   sig("S3", "心情倾向", "挺高兴的", "2026-11-27T10:05:00")]
        r = build_daily_report("E001", "2026-11-28", signals, UTTERANCES)
        self.assertEqual(len(r.evidence), 1)

    def test_no_diagnosis_words_in_daily(self):
        signals = [sig("S1", "心情倾向", "翻来覆去", "2026-11-28T10:05:00")]
        r = build_daily_report("E001", "2026-11-28", signals, UTTERANCES)
        blob = str(r.overview) + str(r.four_dimensions) + r.remark
        for banned in ("抑郁", "诊断", "疾病", "患者", "症"):
            self.assertNotIn(banned, blob)

    def test_language_detail_chart_from_code(self):
        signals = [sig("S1", "语言细节", "说过一回了吧", "2026-11-28T10:00:00"),
                   sig("S2", "语言细节", "说过一回了吧", "2026-11-28T11:00:00")]
        r = build_daily_report("E001", "2026-11-28", signals, UTTERANCES)
        self.assertEqual(r.language_detail["说过一回了吧"], 2)  # 代码计数，不是模型生成


if __name__ == "__main__":
    unittest.main()
