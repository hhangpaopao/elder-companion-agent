"""D7–D8 混合检索验收（方案 §4 七步 / §7 A3）。

全部离线：FakeSearch/FakeVector 是测试里造的确定性候选，不是 mock 编造的效果证据。
"""

import unittest
import warnings

from elder_agent.adapters.adapters import AdapterError
from elder_agent.processor.retrieval.retrieval import (
    Candidate, HybridRetriever, rank_candidates, rrf_fuse, should_retrieve,
)
from tests.fakes import FakeSearch, FakeVector, FakeEmbedding, payload, make_retriever


class TestRRF(unittest.TestCase):
    def test_rrf_single_route_scores_are_recomputable(self):
        fused = rrf_fuse([["A", "B"]], k=60)
        self.assertEqual([m for m, _, _ in fused], ["A", "B"])
        self.assertAlmostEqual(fused[0][1], 1.0 / 61)
        self.assertAlmostEqual(fused[1][1], 1.0 / 62)

    def test_rrf_two_routes_sum_and_stable_tie_break(self):
        fused = rrf_fuse([["A", "B"], ["A", "C"]], k=60)
        self.assertEqual(fused[0][0], "A")
        self.assertAlmostEqual(fused[0][1], 2.0 / 61)   # 两路都第一
        self.assertEqual(fused[0][2], [0, 1])
        # B、C 同分 1/62，按 id 升序稳定
        self.assertEqual([m for m, _, _ in fused[1:]], ["B", "C"])

    def test_rrf_duplicate_in_one_route_counted_once(self):
        fused = rrf_fuse([["A", "A", "B"]], k=60)
        self.assertAlmostEqual(fused[0][1], 1.0 / 61)   # 不因重复虚增分数


class TestSevenSteps(unittest.TestCase):
    def test_step1_empty_scope_refused(self):
        r = make_retriever(kw=[payload("M1")])
        with self.assertRaises(AdapterError):
            r.retrieve("记得儿子", [])

    def test_step1_scope_pushed_down_to_both_routes(self):
        r = make_retriever(kw=[payload("M1")], vec=[payload("M2")])
        r.retrieve("记得儿子", ["E001", "E002"])
        self.assertEqual(r.search.calls[0][2], ("E001", "E002"))
        self.assertEqual(r.vector.calls[0][2], ("E001", "E002"))

    def test_step2_one_route_down_other_survives(self):
        r = make_retriever(
            kw=[], vec=[payload("M2")],
        )
        r.search.error = AdapterError("ES 挂了")
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual([c.memory_id for c in result.candidates], ["M2"])
        self.assertEqual(result.degraded[0][0], "keyword")

    def test_step2_both_routes_down_fails_loudly(self):
        r = make_retriever()
        r.search.error = AdapterError("ES 挂了")
        r.vector.error = AdapterError("Qdrant 挂了")
        with self.assertRaises(AdapterError):
            r.retrieve("记得儿子", ["E001"])

    def test_step4_recheck_removes_other_elders(self):
        # 模拟某路权限过滤漏网：混进 E002 的记忆
        r = make_retriever(kw=[payload("M1"), payload("X9", elder="E002")])
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual(result.removed_by_recheck, 1)
        self.assertEqual([c.memory_id for c in result.candidates], ["M1"])

    def test_step4_all_removed_returns_empty_not_leak(self):
        r = make_retriever(kw=[payload("X9", elder="E002")])
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual(result.candidates, [])
        self.assertEqual(result.context_text, "")

    def test_invalid_payload_does_not_crash(self):
        bad = {"memory_id": "M9"}     # 缺 elder_id：无法定序/权限校验
        r = make_retriever(kw=[bad, payload("M1")])
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual(result.dropped_invalid, 1)
        self.assertEqual([c.memory_id for c in result.candidates], ["M1"])

    def test_step5_rerank_default_off_never_called(self):
        def boom(query, candidates):
            raise AssertionError("默认关时不应调用 rerank")
        r = make_retriever(kw=[payload("M1")], reranker=boom)  # enable_rerank 默认 False
        result = r.retrieve("记得儿子", ["E001"])
        self.assertIn("rerank:off", result.steps)

    def test_step5_rerank_failure_skips_without_blocking(self):
        def boom(query, candidates):
            raise RuntimeError("rerank 服务超时")
        r = make_retriever(kw=[payload("M1")], reranker=boom, enable_rerank=True)
        with self.assertLogs("elder_agent.retrieval", level="WARNING") as caught:
            result = r.retrieve("记得儿子", ["E001"])
        self.assertTrue(any("rerank 失败跳过" in m for m in caught.output))
        self.assertEqual([c.memory_id for c in result.candidates], ["M1"])

    def test_step6_priority_and_recency(self):
        cands = [
            Candidate("W1", "E001", "近期对话", layer="working", source_anchor="a", source_time="2026-11-05"),
            Candidate("P1", "E001", "画像", layer="profile", source_anchor="a", source_time="2026-01-01"),
            Candidate("E2", "E001", "事实2", layer="episodic", source_anchor="a", source_time="2026-11-03"),
            Candidate("E1", "E001", "事实1", layer="episodic", source_anchor="a", source_time="2026-11-04"),
        ]
        self.assertEqual([c.memory_id for c in rank_candidates(cands, top_k=4)],
                         ["P1", "E1", "E2", "W1"])

    def test_step6_top_k_fixed(self):
        cands = [payload("M%d" % i) for i in range(10)]
        r = make_retriever(kw=cands, top_k=3)
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual(len(result.candidates), 3)

    def test_step7_anchor_gate_drops_unanchored(self):
        r = make_retriever(kw=[payload("M1"), payload("M2", anchor="")])
        result = r.retrieve("记得儿子", ["E001"])
        self.assertEqual(result.dropped_no_anchor, 1)
        self.assertEqual([c.memory_id for c in result.candidates], ["M1"])
        self.assertIn("关于 M1 的记忆", result.context_text)
        self.assertIn("锚点:原文", result.context_text)
        self.assertNotIn("M2", result.context_text)

    def test_seven_step_trace_complete(self):
        r = make_retriever(kw=[payload("M1")])
        result = r.retrieve("记得儿子", ["E001"])
        for marker in ("scope:", "recall:", "rrf:", "recheck:", "rerank:", "context:", "anchor_gate:"):
            self.assertTrue(any(s.startswith(marker) for s in result.steps), marker)


class TestOnDemand(unittest.TestCase):
    def test_recall_question_triggers(self):
        self.assertTrue(should_retrieve("你还记得上次儿子来看我吗"))

    def test_small_talk_does_not_trigger(self):
        self.assertFalse(should_retrieve("今天阳光很好"))


class TestLoopIntegration(unittest.TestCase):
    """D8 按需检索接进 Loop：闲聊不调检索，问往事才调，失败不阻塞对话。"""

    def setUp(self):
        import elder_agent.adapters.adapters as ad
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, CountingLLM

        self.claim = CLAIM_OK
        self.Loop = ConversationLoop
        self.LLM = CountingLLM
        self.storage = ad.MockStorage()

    def test_small_talk_skips_retrieval(self):
        retriever = make_retriever(kw=[payload("M1")])
        lp = self.Loop(storage=self.storage, llm=self.LLM(), retriever=retriever)
        r = lp.run(self.claim, "今天阳光很好", "int-1")
        self.assertEqual(r.status, "ok")
        self.assertEqual(retriever.search.calls, [])      # 没下推检索
        self.assertEqual(r.retrieval_context, "")

    def test_recall_question_runs_retrieval(self):
        retriever = make_retriever(kw=[payload("M1")])
        lp = self.Loop(storage=self.storage, llm=self.LLM(), retriever=retriever)
        r = lp.run(self.claim, "你还记得儿子上次来吗", "int-2")
        self.assertEqual(len(retriever.search.calls), 1)
        self.assertEqual(retriever.search.calls[0][2], ("E001",))
        self.assertIn("关于 M1 的记忆", r.retrieval_context)
        self.assertTrue(r.reply)                           # 有上下文仍正常生成

    def test_retrieval_failure_does_not_block_dialogue(self):
        retriever = make_retriever()
        retriever.search.error = AdapterError("ES 挂了")
        retriever.vector.error = AdapterError("Qdrant 挂了")
        lp = self.Loop(storage=self.storage, llm=self.LLM(), retriever=retriever)
        r = lp.run(self.claim, "记得儿子吗", "int-3")
        self.assertEqual(r.status, "ok")
        self.assertTrue(r.reply)                            # 检索挂了对话仍可用
        self.assertIn("两路召回均无结果", r.retrieval_error)
        from elder_agent.security.events import pairing_ok
        self.assertTrue(pairing_ok(r.events)[0])           # 失败 span 也闭合

    def test_resume_restores_retrieval_context(self):
        retriever = make_retriever(kw=[payload("M1")])
        lp = self.Loop(storage=self.storage, llm=self.LLM(), retriever=retriever)
        lp.run(self.claim, "记得儿子吗", "int-4")
        lp2 = self.Loop(storage=self.storage, llm=self.LLM(), retriever=retriever)
        again = lp2.run(self.claim, "记得儿子吗", "int-4")  # 命中幂等跳过
        self.assertIn("generate", again.steps_skipped)
        self.assertIn("关于 M1 的记忆", again.retrieval_context)  # 断点恢复不丢上下文


if __name__ == "__main__":
    unittest.main()
