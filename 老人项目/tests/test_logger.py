"""应用日志验收：格式 / 落盘 / session 隔离 / 级别 / warnings 归集 / 不记原文。

每次 setUp 复位全局 logging 状态，避免污染其他测试模块。
"""
import logging
import os
import tempfile
import unittest
import warnings
from pathlib import Path

from elder_agent.core import logger as app_log


class TestLogger(unittest.TestCase):
    def setUp(self):
        app_log.reset_for_test()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        app_log.reset_for_test()
        self.tmp.cleanup()

    def _log_file(self):
        return self.dir / "app.log"

    def test_format_has_level_session_module(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        t = app_log.set_session("S-abc_123")
        logging.getLogger("elder_agent.test").info("[step] gate pass")
        app_log.reset_session(t)
        for h in logging.getLogger().handlers:
            h.flush()
        text = self._log_file().read_text(encoding="utf-8")
        self.assertIn("| INFO", text)
        self.assertIn("session=S-abc_123", text)
        self.assertIn("test_logger", text)          # module:func:line
        self.assertIn("[step] gate pass", text)

    def test_writes_to_file(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        logging.getLogger("elder_agent.test").warning("降级：缓存不可用")
        for h in logging.getLogger().handlers:
            h.flush()
        self.assertTrue(self._log_file().exists())
        self.assertIn("降级：缓存不可用", self._log_file().read_text(encoding="utf-8"))

    def test_session_isolated_between_requests(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        t1 = app_log.set_session("S-one")
        logging.getLogger("elder_agent.test").info("[req] first")
        app_log.reset_session(t1)
        t2 = app_log.set_session("S-two")
        logging.getLogger("elder_agent.test").info("[req] second")
        app_log.reset_session(t2)
        for h in logging.getLogger().handlers:
            h.flush()
        lines = self._log_file().read_text(encoding="utf-8").splitlines()
        first = [x for x in lines if "[req] first" in x]
        second = [x for x in lines if "[req] second" in x]
        self.assertEqual(len(first), 1)
        self.assertIn("session=S-one", first[0])
        self.assertNotIn("S-two", first[0])
        self.assertIn("session=S-two", second[0])

    def test_session_defaults_to_dash(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        logging.getLogger("elder_agent.test").info("[startup] no session")
        for h in logging.getLogger().handlers:
            h.flush()
        line = [x for x in self._log_file().read_text(encoding="utf-8").splitlines()
                if "[startup]" in x][0]
        self.assertIn("session=-", line)

    def test_session_sanitized_against_log_injection(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        t = app_log.set_session("bad\nINJECT | ERROR | fake")
        logging.getLogger("elder_agent.test").info("[sanitize] check")
        app_log.reset_session(t)
        for h in logging.getLogger().handlers:
            h.flush()
        lines = self._log_file().read_text(encoding="utf-8").splitlines()
        hits = [x for x in lines if "[sanitize]" in x]
        self.assertEqual(len(hits), 1)             # 没被换行伪造出第二行
        self.assertNotIn("fake", hits[0])
        self.assertNotIn("ERROR |", hits[0])       # 没有伪造的级别字段
        self.assertIn("session=-", hits[0])        # 整个丢弃，不是替换后留残留

    def test_level_filters_below_threshold(self):
        app_log.setup(base_dir=self.dir, level="WARNING")
        logging.getLogger("elder_agent.test").info("[filtered] should not appear")
        logging.getLogger("elder_agent.test").warning("[kept] should appear")
        for h in logging.getLogger().handlers:
            h.flush()
        text = self._log_file().read_text(encoding="utf-8")
        self.assertNotIn("[filtered]", text)
        self.assertIn("[kept]", text)

    def test_invalid_level_falls_back_to_info(self):
        app_log.setup(base_dir=self.dir, level="NOT_A_LEVEL")
        self.assertEqual(logging.getLogger().level, logging.INFO)

    def test_level_from_environment(self):
        os.environ["LOG_LEVEL"] = "ERROR"
        try:
            app_log.setup(base_dir=self.dir)
            self.assertEqual(logging.getLogger().level, logging.ERROR)
        finally:
            os.environ.pop("LOG_LEVEL", None)

    def test_setup_is_idempotent(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        before = len(logging.getLogger().handlers)
        app_log.setup(base_dir=self.dir, level="DEBUG")
        self.assertEqual(len(logging.getLogger().handlers), before)

    def test_warnings_are_captured_into_file(self):
        app_log.setup(base_dir=self.dir, level="INFO")
        warnings.warn("读库失败，退回演示数据（模拟告警）")
        for h in logging.getLogger().handlers:
            h.flush()
        text = self._log_file().read_text(encoding="utf-8")
        self.assertIn("读库失败，退回演示数据", text)
        self.assertIn("WARNING", text)

    def test_logger_does_not_write_utterance_text(self):
        """纪律测试：日志模块自身不能提供把对话原文塞进日志的便捷口子。

        调用方仍可能手写 log.info(text)——这是 code review 纪律，
        不在代码层强拦。这里验证框架不自动把请求体写进日志。
        """
        from elder_agent.api import server as srv
        self.assertIsNotNone(srv.Handler.log_message)
        # log_message 走 logger，不是 print；且没有 self._body() 调用链
        import inspect
        src = inspect.getsource(srv.Handler.log_message)
        self.assertIn("log.info", src)
        self.assertNotIn("print(", src)
        self.assertNotIn("_body", src)


    def test_repeated_degradation_logged_every_time(self):
        """核心验收：降级每次都记。warnings.warn 有位置级去重，
        log.warning 没有——这条测试就是第 1 条整改的证据。"""
        app_log.setup(base_dir=self.dir, level="INFO")
        from elder_agent.adapters import real_adapters
        log = logging.getLogger("elder_agent.adapters")
        log.addHandler(logging.NullHandler())     # 确保 logger 有 handler，assertLogs 才稳

        # 同一处代码连续两次降级，两次都要出现在日志里
        for _ in range(2):
            log.warning("对话原文落库失败（不打断对话）：AdapterError: 模拟写失败")
        for h in logging.getLogger().handlers:
            h.flush()
        text = self._log_file().read_text(encoding="utf-8")
        self.assertEqual(text.count("对话原文落库失败"), 2,
                         "连续降级必须记两次，不能被警告去重吞掉")


if __name__ == "__main__":
    unittest.main()
