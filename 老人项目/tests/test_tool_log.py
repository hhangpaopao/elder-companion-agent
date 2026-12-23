"""工具级日志验收：一眼看出「调了什么工具 / 什么时候起止 / 用了多久」。

针对用户提出的两个日志缺口：
1. 日志不能反映工具使用时间；
2. 日志不能直观看出调用什么工具。

只测日志本身，不改业务链路。每条断言都能证伪：把 emit_pair 里的
log.info/log.warning 删掉，对应测试必须失败。
"""
import logging
import tempfile
import time
import unittest
from pathlib import Path

from elder_agent.core import logger as app_log
from elder_agent.security.events import EventSink, emit_pair

SID = "sess-E001-abc123def456"


def _lines(text, prefix):
    return [ln for ln in text.splitlines() if prefix in ln]


class TestToolCallLog(unittest.TestCase):
    def setUp(self):
        app_log.reset_for_test()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        app_log.setup(base_dir=self.dir, level="INFO")
        self.token = app_log.set_session(SID)

    def tearDown(self):
        app_log.reset_session(self.token)
        app_log.reset_for_test()
        self.tmp.cleanup()

    def _read(self):
        for h in logging.getLogger().handlers:
            h.flush()
        return (self.dir / "app.log").read_text(encoding="utf-8")

    def test_start_and_end_name_the_tool(self):
        """缺口 2：日志里必须直接出现工具名，不用去 event.detail 里翻。"""
        sink = EventSink()
        with emit_pair(sink, "call-gate-000001", SID, "E001",
                       "loop.gate", detail="target=E001"):
            pass
        text = self._read()
        starts = _lines(text, "tool.start")
        ends = _lines(text, "tool.end")
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(ends), 1)
        self.assertIn("tool=loop.gate", starts[0])
        self.assertIn("tool=loop.gate", ends[0])
        self.assertIn("call=call-gate-000001", starts[0])
        self.assertIn("call=call-gate-000001", ends[0])

    def test_end_reports_elapsed_and_matches_event(self):
        """缺口 1 + 数值一致：日志 elapsed_ms 必须等于 event.elapsed_ns/1e6。"""
        sink = EventSink()
        with emit_pair(sink, "call-gen-000002", SID, "E001", "loop.generate"):
            time.sleep(0.002)
        text = self._read()
        end = _lines(text, "tool.end")[0]
        self.assertIn("elapsed_ms=", end)
        self.assertIn("status=ok", end)
        logged_ms = float(end.split("elapsed_ms=")[1].split()[0])
        ev = [e for e in sink.events if e.kind == "end"][0]
        self.assertAlmostEqual(logged_ms, ev.elapsed_ns / 1e6, places=3)
        self.assertGreater(ev.elapsed_ns, 0)

    def test_start_and_end_carry_wall_timestamps(self):
        """缺口 1：起止靠日志自带墙钟时间戳体现，两行都在同一日志文件里。"""
        sink = EventSink()
        with emit_pair(sink, "call-done-000003", SID, "E001", "loop.done"):
            pass
        text = self._read()
        starts = _lines(text, "tool.start")
        ends = _lines(text, "tool.end")
        self.assertEqual(len(starts) + len(ends), 2)
        self.assertRegex(starts[0], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
        self.assertRegex(ends[0], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")

    def test_session_is_attached(self):
        """排障要能按会话把工具链路串起来。"""
        sink = EventSink()
        with emit_pair(sink, "call-1", SID, "E001", "loop.gate"):
            pass
        line = _lines(self._read(), "tool.end")[0]
        self.assertIn("session=" + SID, line)

    def test_failure_logs_type_and_elapsed_not_message(self):
        """异常路径：记失败类型与耗时，但不把异常文案（可能含原文）写进日志。"""
        sink = EventSink()
        secret = "老人身份证号110101199001011234"
        with self.assertRaises(ValueError):
            with emit_pair(sink, "call-fail", SID, "E001", "loop.generate"):
                raise ValueError(secret)
        text = self._read()
        cancels = _lines(text, "tool.cancel")
        self.assertEqual(len(cancels), 1)
        self.assertIn("tool=loop.generate", cancels[0])
        self.assertIn("fail=ValueError", cancels[0])
        self.assertIn("elapsed_ms=", cancels[0])
        self.assertNotIn(secret, text)
        self.assertNotIn("110101", text)
        # event 里仍按原纪律保留失败文案（那是审计，不是日志），不受影响
        ev = [e for e in sink.events if e.kind == "cancel"][0]
        self.assertIsNotNone(ev.elapsed_ns)

    def test_interrupt_patched_cancels_are_logged(self):
        """断线补 cancel 也要有工具名与耗时，否则中断时又看不出调用了什么。"""
        sink = EventSink()
        # 直接留一个未闭合 span（模拟进程中断），不经过 emit_pair 的 finally
        sink.mark_open("call-open", time.perf_counter_ns(), SID, "E001", "loop.retrieve")
        patched = sink.interrupt("shutdown")
        self.assertEqual(patched, ["call-open"])
        text = self._read()
        cancels = _lines(text, "interrupt:shutdown")
        self.assertEqual(len(cancels), 1)
        self.assertIn("tool=loop.retrieve", cancels[0])
        self.assertIn("elapsed_ms=", cancels[0])

    def test_tool_params_not_logged(self):
        """纪律：detail/参数不进日志，只进 event。"""
        sink = EventSink()
        with emit_pair(sink, "call-2", SID, "E001",
                       "loop.gate", detail="target=E001&secret=不该出现"):
            pass
        text = self._read()
        self.assertNotIn("secret=不该出现", text)
        self.assertIn("target=E001&secret=不该出现",
                      [e.detail for e in sink.events if e.kind == "start"][0])

    def test_grep_prefix_isolates_tool_chain(self):
        """满屏 HTTP 访问行里，用 tool. 前缀能单独捞出工具链路。"""
        sink = EventSink()
        with emit_pair(sink, "call-3", SID, "E001", "loop.gate"):
            pass
        logging.getLogger("elder_agent.server").info('"GET /agent/health HTTP/1.1" 200 -')
        text = self._read()
        tool_lines = [ln for ln in text.splitlines() if " tool." in ln]
        self.assertEqual(len(tool_lines), 2)
        self.assertTrue(all("loop.gate" in ln for ln in tool_lines))


if __name__ == "__main__":
    unittest.main()
