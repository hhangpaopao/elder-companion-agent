"""A-05 验收：token 预算（代码层硬上限）。

现在只有 usage 埋点、没有上限，一个循环 bug 就能把额度跑空。
这里把阈值调到 100 token，断言第 2 句起不再调模型、返回固定话术、event 里有原因。
"""

import time
import unittest

from elder_agent.adapters.adapters import MockStorage
from elder_agent.core.config import Config
from elder_agent.processor.chat.loop import BUDGET_FALLBACK, ConversationLoop
from elder_agent.security.events import pairing_ok
from tests.fakes import CLAIM_OK, UsageLLM

USAGE = {"prompt_tokens": 60, "completion_tokens": 60, "model": "qwen-plus"}


def _loop(budget="100", storage=None, usage=USAGE):
    cfg = Config({"TOKEN_BUDGET_DAY": budget})
    llm = UsageLLM(dict(usage) if usage else None)
    return ConversationLoop(cfg=cfg, storage=storage or MockStorage(), llm=llm), llm


class TestTokenBudget(unittest.TestCase):
    def test_second_round_degrades_and_stops_calling_model(self):
        lp, llm = _loop()
        first = lp.run(CLAIM_OK, "今天挺高兴的", "s-b1")
        self.assertEqual(first.status, "ok")
        self.assertEqual(first.budget_exceeded, "")
        self.assertEqual(llm.calls, 1)

        second = lp.run(CLAIM_OK, "再说两句", "s-b2")
        self.assertEqual(second.status, "ok")
        self.assertEqual(second.reply, BUDGET_FALLBACK)
        self.assertIn("used=120", second.budget_exceeded)
        self.assertEqual(llm.calls, 1, "超预算后不能再调模型")
        self.assertIn("budget_exceeded", [e.kind for e in second.events])
        # 预算事件不进配对计数，A8 仍成立
        self.assertTrue(pairing_ok(second.events)[0])

    def test_budget_event_carries_reason(self):
        lp, _ = _loop()
        lp.run(CLAIM_OK, "第一句", "s-b3")
        res = lp.run(CLAIM_OK, "第二句", "s-b4")
        ev = [e for e in res.events if e.kind == "budget_exceeded"][0]
        self.assertIn("day_used=120", ev.detail)
        self.assertIn("limit=100", ev.detail)

    def test_zero_budget_disables_the_guard(self):
        lp, llm = _loop(budget="0")
        for i in range(3):
            res = lp.run(CLAIM_OK, "第%d句" % i, "s-off-%d" % i)
            self.assertEqual(res.budget_exceeded, "")
        self.assertEqual(llm.calls, 3)

    def test_usage_absent_never_triggers_budget(self):
        # 模型不返回 usage 时不能编造消耗，也不能误判超限
        lp, llm = _loop(budget="1", usage=None)
        for i in range(2):
            res = lp.run(CLAIM_OK, "第%d句" % i, "s-none-%d" % i)
            self.assertEqual(res.budget_exceeded, "")
        self.assertEqual(llm.calls, 2)

    def test_usage_counting_failure_does_not_block_chat(self):
        # 预算是防跑飞，不是安全闸：统计失败要放行并留日志，不能因此不让人说话
        class BrokenSum(MockStorage):
            def sum_usage(self, elder_id, day):
                raise RuntimeError("库挂了")

        lp, llm = _loop(storage=BrokenSum())
        res = lp.run(CLAIM_OK, "今天挺高兴的", "s-broken")
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.budget_exceeded, "")
        self.assertEqual(llm.calls, 1)

    def test_budget_resets_next_day(self):
        lp, llm = _loop()
        day1 = time.mktime((2026, 12, 2, 10, 0, 0, 0, 0, -1))
        day2 = time.mktime((2026, 12, 3, 10, 0, 0, 0, 0, -1))
        lp.run(CLAIM_OK, "第一天", "s-d1", now=day1)
        res = lp.run(CLAIM_OK, "第二天", "s-d2", now=day2)
        self.assertEqual(res.budget_exceeded, "", "跨天必须清零，否则第二天一开口就被拦")
        self.assertEqual(llm.calls, 2)

    def test_degraded_round_replays_same_reply(self):
        # 降级结果也要写 checkpoint：同一 session 续跑不能"这次又有额度了"重新生成
        lp, llm = _loop()
        lp.run(CLAIM_OK, "第一句", "s-r1")
        first = lp.run(CLAIM_OK, "第二句", "s-r2")
        again = lp.run(CLAIM_OK, "第二句", "s-r2")
        self.assertEqual(again.reply, first.reply)
        self.assertIn("generate", again.steps_skipped)
        self.assertEqual(llm.calls, 1)


if __name__ == "__main__":
    unittest.main()
