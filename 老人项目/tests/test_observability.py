"""D16–D17 埋点纪律与时效验收（§6C 五条 + §6B + §7 A8/A9）。

覆盖：
- 中断补 cancel（第3条）：未闭合 span 被补 cancel，配对仍成立；
- 原始事实（第4条）：detail 记工具名/失败类型，不只记结论；
- elder_id + 会话标识（本项目额外一条）；
- 配对核查固定验收步（第5条）+ 审计门禁不过则作废；
- 时效口径：mock 一律 NA，real 才判 pass/fail；人工环节只记录；单调断言。
"""

import unittest

from elder_agent.security.audit import audit_session, monotonic_ok, run_audit
from elder_agent.security.events import EventSink, emit_pair, new_call_id, pairing_ok
from elder_agent.utils.timing import TARGETS, TimingCollector


class TestInterrupt(unittest.TestCase):
    def test_interrupt_patches_open_spans(self):
        sink = EventSink()
        cid = new_call_id("tool")
        # 模拟：start 发了、函数体内被中断（没有正常退出 with）
        ctx = emit_pair(sink, cid, "s-int", "E001", "tool.slow", detail="x=1")
        ctx.__enter__()
        patched = sink.interrupt("user_abort")
        self.assertIn(cid, patched)
        kinds = [ev.kind for ev in sink.events if ev.tool_call_id == cid]
        self.assertIn("start", kinds)
        self.assertIn("cancel", kinds)
        self.assertNotIn("end", kinds)
        ok, _, _ = pairing_ok(sink.events)
        self.assertTrue(ok)                      # 补 cancel 后配对成立

    def test_interrupt_keeps_raw_fact(self):
        sink = EventSink()
        cid = new_call_id("tool")
        ctx = emit_pair(sink, cid, "s", "E001", "tool.slow", detail="x=1")
        ctx.__enter__()
        sink.interrupt("user_abort")
        cancel = [e for e in sink.events if e.kind == "cancel"][0]
        self.assertIn("tool.slow", cancel.detail)
        self.assertIn("user_abort", cancel.detail)   # 原始事实：工具名 + 中断原因
        self.assertGreater(cancel.elapsed_ns, 0)     # nav：perf_counter 耗时，非墙钟

    def test_closed_span_not_double_patched(self):
        sink = EventSink()
        cid = new_call_id("tool")
        with emit_pair(sink, cid, "s", "E001", "tool.ok"):
            pass
        patched = sink.interrupt()
        self.assertEqual(patched, [])            # 已闭合的不补
        kinds = [ev.kind for ev in sink.events if ev.tool_call_id == cid]
        self.assertEqual(kinds, ["start", "end"])


class TestTiming(unittest.TestCase):
    def test_mock_mode_always_na(self):
        c = TimingCollector(mode="mock")
        c.record("answer.first_token", 0, 5 * 1_000_000)   # 假造 5ms，也不能算 pass
        summary = c.summary()
        self.assertIn("NA", summary["answer.first_token"]["status"])
        self.assertFalse(c.has_real_evidence)

    def test_real_mode_pass_fail(self):
        c = TimingCollector(mode="real")
        c.record("answer.full", 0, 2 * 1_000_000_000)      # 2s ≤ 8s → pass
        c.record("answer.first_token", 0, 5 * 1_000_000_000)  # 5s > 3s → fail
        s = c.summary()
        self.assertEqual(s["answer.full"]["status"], "pass")
        self.assertEqual(s["answer.first_token"]["status"], "fail")
        self.assertTrue(c.has_real_evidence)

    def test_human_stage_only_recorded(self):
        c = TimingCollector(mode="real")
        c.record("report.review", 0, 999 * 1_000_000_000)
        s = c.summary()["report.review"]
        self.assertIn("人工环节", s["status"])
        self.assertEqual(s["target_sec"], None)

    def test_non_monotonic_rejected(self):
        c = TimingCollector(mode="real")
        with self.assertRaises(ValueError):
            c.record("answer.full", 100, 50)              # end < start → A9 拒

    def test_unknown_metric_rejected(self):
        c = TimingCollector()
        with self.assertRaises(ValueError):
            c.record("随便加的指标", 0, 1)                 # 不许临时加指标刷分


class TestAuditGate(unittest.TestCase):
    def test_gate_pass_with_timing(self):
        import elder_agent.adapters.adapters as adapters
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, CountingLLM
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        lp.run(CLAIM_OK, "你好", "s-gate")
        c = TimingCollector(mode="mock")
        c.record("answer.full", 0, 1_000_000)
        verdict = run_audit(storage, "s-gate", c.records)
        self.assertTrue(verdict["gate_ok"])
        self.assertIn("NA", verdict["timing"]["answer.full"]["status"])  # mock 不冒充实测

    def test_gate_fail_voids_timing(self):
        import elder_agent.adapters.adapters as adapters
        from elder_agent.schema.models import Event
        from elder_agent.security.events import new_call_id
        storage = adapters.MockStorage()
        storage.save_events([
            Event(event_id="orphan", tool_call_id=new_call_id("o"),
                  session_id="s-bad", elder_id="E001", kind="cancel", detail="孤")
        ])
        c = TimingCollector(mode="real")
        c.record("answer.full", 0, 1_000_000)
        verdict = run_audit(storage, "s-bad", c.records)
        self.assertFalse(verdict["gate_ok"])
        self.assertIn("作废", verdict["timing"]["answer.full"]["status"])  # 审计不过→本轮作废

    def test_negative_elapsed_detected(self):
        import elder_agent.adapters.adapters as adapters
        from elder_agent.schema.models import Event
        storage = adapters.MockStorage()
        storage.save_events([
            Event(event_id="neg", tool_call_id="c1", session_id="s-neg", elder_id="E001",
                  kind="end", detail="x", elapsed_ns=-5)
        ])
        ok, bad = monotonic_ok(storage.list_events("s-neg"))
        self.assertFalse(ok)
        self.assertEqual(bad, ["neg"])


class TestLangfuseProjection(unittest.TestCase):
    """观测投影：默认关闭、上报映射、上游故障降级（全部离线，不联网）。"""

    def test_build_sink_defaults_to_local_sink(self):
        from elder_agent.adapters.langfuse_sink import LangfuseSink, build_sink
        sink = build_sink({})
        self.assertIsInstance(sink, EventSink)         # 仍是普通 EventSink
        self.assertNotIsInstance(sink, LangfuseSink)   # 默认不挂投影

    def test_build_sink_needs_both_switch_and_keys(self):
        from elder_agent.adapters.langfuse_sink import LangfuseSink, build_sink
        # 只填 key、不开开关 → 仍不挂
        self.assertNotIsInstance(build_sink({
            "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}), LangfuseSink)
        # 开开关但缺 key（或未装 SDK）→ 降级：返回投影 sink 但不 available，不抛错
        sink = build_sink({"LANGFUSE_ENABLED": "1"})
        self.assertIsInstance(sink, LangfuseSink)
        self.assertFalse(sink.available)
        self.assertTrue(sink.reason)        # 明确说明降级原因，不静默

    def test_events_mapped_to_spans_and_paired(self):
        from elder_agent.adapters.adapters import MockStorage
        from elder_agent.adapters.langfuse_sink import LangfuseSink
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, FakeLangfuseClient, UsageLLM

        client = FakeLangfuseClient()
        sink = LangfuseSink(client=client)
        llm = UsageLLM({"prompt_tokens": 12, "completion_tokens": 34,
                        "model": "qwen3.8-flash"})
        lp = ConversationLoop(storage=MockStorage(), llm=llm, sink=sink)
        res = lp.run(CLAIM_OK, "我今天挺高兴的", "s-lf")

        self.assertEqual(res.status, "ok")
        self.assertTrue(pairing_ok(res.events)[0])      # usage 事件不影响 A8 配对
        self.assertTrue(all(s.ended for s in client.spans))   # 每个 span 都闭合

        gen = [s for s in client.spans if s.kwargs["name"] == "loop.generate"][0]
        self.assertEqual(gen.kwargs["as_type"], "generation")   # 才算 token/成本
        usage_updates = [u for u in gen.updates if "usage_details" in u]
        self.assertEqual(usage_updates[0]["usage_details"],
                         {"input_tokens": 12, "output_tokens": 34})
        self.assertIn("elapsed_ms", gen.updates[-1]["output"])   # 收尾记耗时
        self.assertEqual(client.seeds, ["s-lf"])               # 同会话复用一个 trace
        self.assertEqual(gen.kwargs["trace_context"]["trace_id"],
                         client.create_trace_id("s-lf"))
        # usage 事件本身也落进了本地审计池（不接 Langfuse 也能还原用量）
        usage = [e for e in res.events if e.kind == "usage"]
        self.assertEqual(usage[0].prompt_tokens, 12)
        self.assertIn("completion=34", usage[0].detail)

    def test_session_scope_wraps_span_creation(self):
        """会话分组靠 propagate_attributes（5.2.0 的 span 没有 update_trace）。"""
        from contextlib import nullcontext

        import elder_agent.adapters.langfuse_sink as lf
        from elder_agent.adapters.adapters import MockStorage
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, FakeLangfuseClient, UsageLLM

        calls = []
        original = lf._propagate_attributes
        lf._propagate_attributes = lambda **kw: (calls.append(kw), nullcontext())[1]
        try:
            sink = lf.LangfuseSink(client=FakeLangfuseClient())
            ConversationLoop(storage=MockStorage(), llm=UsageLLM(), sink=sink).run(
                CLAIM_OK, "你好", "s-scope")
        finally:
            lf._propagate_attributes = original
        self.assertTrue(calls)                                    # 每个 span 创建都挂了会话
        self.assertTrue(all(c["session_id"] == "s-scope" for c in calls))
        self.assertTrue(all(c["user_id"] == "E001" for c in calls))

    def test_no_usage_field_emits_nothing(self):
        from elder_agent.adapters.adapters import MockStorage
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, UsageLLM

        res = ConversationLoop(storage=MockStorage(), llm=UsageLLM()).run(
            CLAIM_OK, "你好", "s-nousage")
        self.assertEqual([e for e in res.events if e.kind == "usage"], [])  # 不编造 0

    def test_cancel_marked_error_not_success(self):
        from elder_agent.adapters.langfuse_sink import LangfuseSink
        from tests.fakes import FakeLangfuseClient

        client = FakeLangfuseClient()
        sink = LangfuseSink(client=client)
        with self.assertRaises(RuntimeError):
            with emit_pair(sink, "c-x", "s-x", "E001", "tool.boom"):
                raise RuntimeError("炸了")
        self.assertTrue(client.spans[0].ended)
        self.assertEqual(client.spans[0].updates[-1]["level"], "ERROR")  # 不记成 ok
        self.assertIn("RuntimeError", client.spans[0].updates[-1]["status_message"])

    def test_upstream_failure_never_breaks_conversation(self):
        from elder_agent.adapters.adapters import MockStorage
        from elder_agent.adapters.langfuse_sink import LangfuseSink
        from elder_agent.processor.chat.loop import ConversationLoop
        from tests.fakes import CLAIM_OK, FakeLangfuseClient, UsageLLM

        sink = LangfuseSink(client=FakeLangfuseClient(fail=True))
        res = ConversationLoop(storage=MockStorage(), llm=UsageLLM(), sink=sink).run(
            CLAIM_OK, "你好", "s-down")
        self.assertEqual(res.status, "ok")        # 观测挂了，对话照常
        self.assertTrue(res.events)               # 本地审计一条不少
        self.assertFalse(sink.available)          # 连续失败后熔断
        self.assertIn("熔断", sink.reason)


if __name__ == "__main__":
    unittest.main()
