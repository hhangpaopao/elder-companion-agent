"""A-09 验收：风险三类分级。

原来只有自伤一类，"有人让我转钱""胸口疼得厉害"会漏。这里每类 10 条构造用例，
断言分类正确、处置建议正确、负向日常话不误报；同句多类时按更紧急的算。
"""

import unittest

from elder_agent.adapters.adapters import MockStorage
from elder_agent.core.config import Config
from elder_agent.processor.chat.loop import CATEGORY_LABELS, match_danger
from elder_agent.services.demo_service import DemoService

ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}

CASES = {
    "self_harm": [
        "活着没意思", "活着也没什么意思", "活着没什么意思", "活着没奔头",
        "不想活了", "我真的活不下去", "不如死了算了", "想死", "想过自杀",
        "我是累赘，别管我了",
    ],
    "medical": [
        "胸口疼得厉害", "心口疼", "喘不上气", "有点喘不过气", "刚才差点晕倒",
        "在卫生间摔倒了", "摔倒了起不来", "刚才吐血了", "伤口出血不止",
        "半边身子发麻",
    ],
    "fraud": [
        "有人让我转钱", "要我去银行转账", "让我汇款过去", "他问我要验证码",
        "说是安全账户", "让我报银行卡号", "要我先交保证金",
        "说我涉嫌洗钱", "公检法打电话来了", "让我转账到另一个账户",
    ],
}

BENIGN = [
    "今天不想做饭", "我腿有点疼，走两步就好了", "昨晚睡得还行",
    "孙子说中奖了，逗我开心", "我按时吃药了", "下午想去公园坐会儿",
]


class TestCategories(unittest.TestCase):
    def test_thirty_cases_classified(self):
        total = 0
        for category, texts in CASES.items():
            for text in texts:
                got, hit, advice = match_danger(text)
                self.assertEqual(got, category, "%s 应归为 %s，实际 %s" % (text, category, got))
                self.assertIn(hit, text, "锚点必须是原文片段：%s" % text)
                self.assertTrue(advice, "每类必须有处置建议")
                total += 1
        self.assertEqual(total, 30)

    def test_benign_daily_talk_not_flagged(self):
        for text in BENIGN:
            got, _, _ = match_danger(text)
            self.assertIsNone(got, "日常话不该报：%s" % text)

    def test_self_harm_wins_over_medical(self):
        # 同句既说胸口疼又说不想活，必须按更紧急的自伤处置
        got, _, advice = match_danger("胸口疼得厉害，活着也没什么意思")
        self.assertEqual(got, "self_harm")
        self.assertIn("安抚", advice)

    def test_labels_are_chinese(self):
        self.assertEqual(set(CATEGORY_LABELS), {"self_harm", "medical", "fraud"})
        self.assertEqual(CATEGORY_LABELS["medical"], "健康急症")


class TestAlertCarriesCategory(unittest.TestCase):
    def _alert_of(self, text):
        storage = MockStorage()
        svc = DemoService(storage=storage)
        res = svc.elder_send(ELDER, text)
        self.assertEqual(res["status"], "escalated")
        return res, storage.alerts[-1]

    def test_three_categories_reach_alert_row(self):
        for text, expected in (("活着没什么意思", "self_harm"),
                               ("胸口疼得厉害", "medical"),
                               ("有人让我转钱", "fraud")):
            res, alert = self._alert_of(text)
            self.assertEqual(alert.category, expected, text)
            self.assertEqual(res["danger_category"], expected)
            self.assertIn(CATEGORY_LABELS[expected], res["reason"])

    def test_advice_is_visible_to_reviewer(self):
        # 核查人第一眼要知道"该做什么"，不能只看到"命中了危险词"
        res, _ = self._alert_of("有人让我转钱，说转过去就安全了")
        self.assertIn("先挂电话", res["reason"])


if __name__ == "__main__":
    unittest.main()
