"""只读回放器验收（从 老人项目 目录：python -m unittest discover -s tests -t . -q）。

覆盖：
1. 正常一轮：步骤按语义顺序还原、配对通过、usage 挂到 generate、checkpoint 产出可见；
2. 异常路径：cancel 如实标 cancel，不冒充 end；
3. 缺 start：标 unpaired + 警告，不补造 span；
4. 只有 start：标 unclosed + 警告；
5. 无数据：not_found，不返回空列表冒充成功；
6. 只读：写方法一律 PermissionError，回放全程不写库。
"""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

from elder_agent.adapters.adapters import MockStorage
from elder_agent.schema.models import Checkpoint, Event
from elder_agent.security.events import EventSink, emit_pair, new_call_id
from elder_agent.utils import replay
from elder_agent.utils.replay import ReadOnlyStorage, build_timeline, render_text


def _round_events(sink, session_id="s1", elder_id="E001", reply="您好呀"):
    """造一轮 gate→danger_gate→generate(+usage)→done 的完整埋点。"""
    calls = {}
    for step, name in (("gate", "loop.gate"), ("danger_gate", "loop.danger_gate"),
                       ("generate", "loop.generate"), ("done", "loop.done")):
        cid = new_call_id(step)
        calls[step] = cid
        with emit_pair(sink, cid, session_id, elder_id, name, detail="target=%s" % elder_id):
            pass
    sink.emit(
        event_id="%s-usage" % calls["generate"], tool_call_id=calls["generate"],
        session_id=session_id, elder_id=elder_id, kind="usage",
        detail="llm.usage | model=qwen prompt=812 completion=96",
        prompt_tokens=812, completion_tokens=96,
    )
    return calls


class TestReplayHappyPath(unittest.TestCase):
    def test_order_pairing_usage_and_output(self):
        storage = MockStorage()
        sink = EventSink()
        calls = _round_events(sink)
        storage.save_events(sink.events)
        storage.save_checkpoint(
            Checkpoint("s1", "generate", calls["generate"], {"reply": "您好呀"}))

        timeline = build_timeline(storage, "s1")

        self.assertEqual(timeline["status"], "ok")
        self.assertEqual([s["name"] for s in timeline["steps"]],
                         ["loop.gate", "loop.danger_gate", "loop.generate", "loop.done"])
        self.assertTrue(timeline["pairing"]["ok"])
        self.assertEqual(timeline["warnings"], [])
        generate = timeline["steps"][2]
        self.assertEqual(generate["status"], "end")
        self.assertEqual(generate["usage"], {"prompt_tokens": 812, "completion_tokens": 96})
        self.assertEqual(generate["output"].get("reply"), "您好呀")
        self.assertEqual(timeline["usage_total"], {"prompt_tokens": 812, "completion_tokens": 96})

    def test_retrieve_sits_before_generate(self):
        """retrieve 在 generate 内部先发生：语义顺序必须排在 generate 前。"""
        storage = MockStorage()
        sink = EventSink()
        gen = new_call_id("generate")
        ret = new_call_id("retrieve")
        with emit_pair(sink, gen, "s2", "E001", "loop.generate"):
            with emit_pair(sink, ret, "s2", "E001", "retrieve.hybrid", detail="target=E001"):
                pass
        storage.save_events(sink.events)

        timeline = build_timeline(storage, "s2")
        # 实际执行是 generate start → retrieve → generate end（检索嵌套在生成里）。
        # 扁平时间线按语义序号排：retrieve=2 < generate=3，先展示子步骤再展示父步骤。
        self.assertEqual([s["name"] for s in timeline["steps"]],
                         ["retrieve.hybrid", "loop.generate"])
        self.assertTrue(timeline["pairing"]["ok"])

    def test_render_text_marks_source(self):
        storage = MockStorage()
        sink = EventSink()
        _round_events(sink, session_id="s3")
        storage.save_events(sink.events)

        text = render_text(build_timeline(storage, "s3"))
        self.assertIn("配对：通过", text)
        # 事件已带 seq：口径应改成"按写入顺序"，不再声称"语义重建"
        self.assertIn("按 seq 写入顺序", text)

    def test_render_text_falls_back_when_events_have_no_seq(self):
        storage = MockStorage()
        sink = EventSink()
        _round_events(sink, session_id="s4")
        storage.events = list(sink.events)      # 绕过 save_events，seq 全为 None（旧表场景）

        text = render_text(build_timeline(storage, "s4"))
        self.assertIn("按步骤语义重建", text)


class TestReplayHonesty(unittest.TestCase):
    def test_cancel_is_not_end(self):
        storage = MockStorage()
        sink = EventSink()
        cid = new_call_id("retrieve")
        try:
            with emit_pair(sink, cid, "s4", "E001", "retrieve.hybrid"):
                raise RuntimeError("两路召回都挂了")
        except RuntimeError:
            pass
        storage.save_events(sink.events)

        step = build_timeline(storage, "s4")["steps"][0]
        self.assertEqual(step["status"], "cancel")
        self.assertIn("RuntimeError", step["detail"])

    def test_missing_start_is_flagged(self):
        storage = MockStorage()
        storage.save_events([Event(
            event_id="orphan-end", tool_call_id="orphan", session_id="s5",
            elder_id="E001", kind="end", detail="loop.gate | ok", elapsed_ns=1000000)])

        timeline = build_timeline(storage, "s5")
        self.assertFalse(timeline["pairing"]["ok"])
        self.assertTrue(any("缺 start" in w for w in timeline["warnings"]))
        self.assertFalse(timeline["steps"][0]["paired"])

    def test_unclosed_start_is_flagged(self):
        storage = MockStorage()
        sink = EventSink()
        cid = new_call_id("generate")
        ctx = emit_pair(sink, cid, "s6", "E001", "loop.generate")
        ctx.__enter__()          # 模拟进程在 with 内被杀，没有 end/cancel
        storage.save_events(sink.events)

        timeline = build_timeline(storage, "s6")
        self.assertEqual(timeline["steps"][0]["status"], "unclosed")
        self.assertTrue(any("未闭合" in w for w in timeline["warnings"]))

    def test_not_found_is_explicit(self):
        timeline = build_timeline(MockStorage(), "no-such-session")
        self.assertEqual(timeline["status"], "not_found")
        self.assertEqual(timeline["steps"], [])
        self.assertIn("不返回空时间线冒充", timeline["note"])

    def test_checkpoint_without_events_is_listed(self):
        """续跑时被幂等跳过的步：checkpoint 有、event 无 → 单列，不算丢失。"""
        storage = MockStorage()
        storage.save_events([Event(
            event_id="g-start", tool_call_id="g", session_id="s7",
            elder_id="E001", kind="start", detail="loop.gate | target=E001")])
        storage.save_checkpoint(Checkpoint("s7", "gate", "g", {"decision": "pass"}))
        storage.save_checkpoint(Checkpoint("s7", "generate", "old-gen", {"reply": "旧回复"}))

        timeline = build_timeline(storage, "s7")
        self.assertEqual([s["step"] for s in timeline["checkpoint_skipped"]], ["generate"])


class TestReadOnly(unittest.TestCase):
    def test_writes_are_blocked(self):
        ro = ReadOnlyStorage(MockStorage())
        for name in ("save_events", "save_memory", "save_checkpoint",
                     "save_alert", "close_memory_version", "resolve_alert"):
            with self.assertRaises(PermissionError):
                getattr(ro, name)

    def test_close_is_not_blocked(self):
        class WithClose(MockStorage):
            def __init__(self):
                super().__init__()
                self.closed = False

            def close(self):
                self.closed = True

        ro = ReadOnlyStorage(WithClose())
        ro.close()          # 收尾操作不该被只读包装误伤
        self.assertTrue(ro._inner.closed)

    def test_build_timeline_never_writes(self):
        """把 storage 的写方法替换成抛错实现，回放仍能完成 → 证明全程只读。"""
        class NoWriteStorage(MockStorage):
            def save_events(self, events):
                raise AssertionError("回放不得写库")

            def save_checkpoint(self, checkpoint):
                raise AssertionError("回放不得写库")

        storage = NoWriteStorage()
        sink = EventSink()
        _round_events(sink)
        storage.events = list(sink.events)      # 绕开被禁的 save_events，直接准备数据
        timeline = build_timeline(storage, "s1")
        self.assertEqual(timeline["status"], "ok")


class TestCli(unittest.TestCase):
    """CLI 只验接线与退出码；真实库连接不在单测里做（会依赖外部服务）。"""

    def _run(self, storage, mode, session_id="s1", extra=()):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(replay, "_open_storage",
                               return_value=(storage, SimpleNamespace(mode=mode))), \
                redirect_stdout(out), redirect_stderr(err):
            code = replay.main(["--session-id", session_id] + list(extra))
        return code, out.getvalue(), err.getvalue()

    def test_ok_exit_zero(self):
        storage = MockStorage()
        sink = EventSink()
        _round_events(sink)
        storage.events = list(sink.events)
        code, out, _ = self._run(storage, "real")
        self.assertEqual(code, 0)
        self.assertIn("配对：通过", out)

    def test_json_flag(self):
        storage = MockStorage()
        sink = EventSink()
        _round_events(sink)
        storage.events = list(sink.events)
        code, out, _ = self._run(storage, "real", extra=("--json",))
        self.assertEqual(code, 0)
        self.assertIn('"read_only": true', out)

    def test_not_found_exit_two(self):
        code, _, _ = self._run(MockStorage(), "real", session_id="missing")
        self.assertEqual(code, 2)

    def test_mock_mode_refuses_instead_of_faking(self):
        code, _, err = self._run(None, "mock")
        self.assertEqual(code, 3)
        self.assertIn("不造假数据", err)


if __name__ == "__main__":
    unittest.main()
