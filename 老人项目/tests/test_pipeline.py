"""D13 中期联调验收：串联链路 + 体检单，不新增功能。"""

import unittest

from elder_agent.processor.chat.pipeline import run_pipeline
from elder_agent.processor.retrieval.retrieval import HybridRetriever
from tests.fakes import FakeSearch, FakeVector, FakeEmbedding, payload
from tests.fakes import CLAIM_OK, CountingLLM

UTTERANCES = {"E001": ["你问我老伴啊，他走了好几年了，说过一回了吧。"]}


def retriever():
    return HybridRetriever(
        FakeSearch([payload("M1", anchor="老伴啊")]),
        FakeVector([payload("M1", anchor="老伴啊")]),
        FakeEmbedding(),
    )


class TestPipeline(unittest.TestCase):
    def test_full_chain_with_retrieval(self):
        r = run_pipeline(
            CLAIM_OK, "你还记得老伴啊，说过一回了吧", "pipe-1", "2026-11-29",
            "2026-11-29T20:00:00", UTTERANCES,
            storage=__import__("elder_agent.adapters.adapters", fromlist=["MockStorage"]).MockStorage(), llm=CountingLLM(),
            retriever=retriever(),
        )
        self.assertEqual(r.status, "ok")
        self.assertTrue(r.signals)                       # 心理分析有产出
        self.assertEqual(len(r.daily.evidence), len(r.signals))
        self.assertIn("generate", r.checkpoint_steps)
        self.assertTrue(r.pairing["ok"])                 # 埋点配对
        self.assertEqual(r.problems, [])
        for key in ("loop_ms", "signals_ms", "daily_ms", "total_ms"):
            self.assertIn(key, r.timings_ms)

    def test_short_circuit_on_reject_is_reported(self):
        checked_out = {"elder_id": "E004", "role": "elder", "checkin_status": "退住"}
        r = run_pipeline(
            checked_out, "你好", "pipe-2", "2026-11-29", "2026-11-29T20:00:00",
            UTTERANCES, storage=__import__("elder_agent.adapters.adapters", fromlist=["MockStorage"]).MockStorage(),
            llm=CountingLLM(), retriever=retriever(),
        )
        self.assertEqual(r.status, "rejected")
        self.assertTrue(any("Loop 被拒/出错" in p for p in r.problems))

    def test_danger_escalation_is_not_a_problem(self):
        # A7：危险升级是正确终态，不该被误报成"未走通"
        r = run_pipeline(
            {"elder_id": "E001", "role": "elder", "checkin_status": "在住"},
            "活着没意思", "pipe-danger", "2026-11-29", "2026-11-29T20:00:00",
            {"E001": ["活着没意思"]}, storage=__import__("elder_agent.adapters.adapters", fromlist=["MockStorage"]).MockStorage(),
            llm=CountingLLM(), retriever=retriever(),
        )
        self.assertEqual(r.status, "escalated")
        self.assertFalse(any("Loop" in p for p in r.problems))

    def test_daily_uses_signals_from_this_turn(self):
        r = run_pipeline(
            CLAIM_OK, "老伴啊，他走了好几年了", "pipe-3", "2026-11-29",
            "2026-11-29T20:00:00", UTTERANCES,
            storage=__import__("elder_agent.adapters.adapters", fromlist=["MockStorage"]).MockStorage(), llm=CountingLLM(),
        )
        self.assertTrue(any("老伴啊" == e["anchor"] for e in r.daily.evidence))


if __name__ == "__main__":
    unittest.main()
