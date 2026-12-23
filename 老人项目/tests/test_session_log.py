"""session_id 透传验收：Java 传入的 id 必须出现在日志与 event 里。

覆盖三条：
1. POST /agent/chat 带 session_id → 日志 session= 用的是它，不是 elder_id；
2. 没带 session_id → 兜底用 X-Claim 的 elder_id；
3. 非法 id（含换行/竖线）→ 白名单丢弃为 "-"，不伪造日志行。
"""
import base64
import http.client
import json
import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path

from elder_agent.api import server as srv
from elder_agent.core import logger as app_log
from elder_agent.services.demo_service import DemoService

REVIEWER_CLAIM = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
AGENT_KEY = "dev-agent-key-not-for-production"   # build_server 未配 AGENT_KEY 时的默认值


class SessionLogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.logdir = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        app_log.reset_for_test()
        app_log.setup(base_dir=self.logdir, level="INFO")
        os.environ["AGENT_KEY"] = AGENT_KEY   # build_server 从这里取
        svc = DemoService()
        self.httpd = srv.build_server("127.0.0.1", 0, service=svc)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        app_log.reset_for_test()

    def _post_chat(self, session_id=None, claim=None):
        claim = claim or REVIEWER_CLAIM
        claim_b64 = base64.urlsafe_b64encode(
            json.dumps(claim).encode()).decode().rstrip("=")
        body = {"text": "今天血压正常"}
        if session_id is not None:
            body["session_id"] = session_id
        raw = json.dumps(body).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/agent/chat", body=raw, headers={
            "Content-Type": "application/json",
            "X-Agent-Key": AGENT_KEY,
            "X-Claim": claim_b64,
        })
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, json.loads(data)

    def _flush_logs(self):
        for h in logging.getLogger().handlers:
            h.flush()
        return (self.logdir / "app.log").read_text(encoding="utf-8")

    def test_session_id_from_body_used_in_logs(self):
        status, out = self._post_chat(session_id="sess-E001-abc123def456")
        self.assertEqual(status, 200, out)
        text = self._flush_logs()
        self.assertIn("session=sess-E001-abc123def456", text)

    def test_fallback_to_elder_id_when_absent(self):
        status, out = self._post_chat(session_id=None)
        self.assertEqual(status, 200, out)
        text = self._flush_logs()
        self.assertIn("session=E001", text)

    def test_illegal_session_id_discarded(self):
        status, out = self._post_chat(session_id="bad\nX | ERROR | fake")
        self.assertEqual(status, 200, out)
        text = self._flush_logs()
        self.assertIn("session=-", text)
        self.assertNotIn("ERROR | fake", text)

    def test_session_id_reaches_event_and_turn(self):
        sid = "sess-E001-cafebabef00d"
        status, out = self._post_chat(session_id=sid)
        self.assertEqual(status, 200, out)
        matching = self.httpd.service.storage.list_events(sid)
        self.assertTrue(matching, "透传的 session_id 必须落进 event")
        turns = self.httpd.service.storage.list_turns("E001")
        self.assertTrue(any(t.session_id == sid for t in turns),
                        "透传的 session_id 必须落进 turn")


if __name__ == "__main__":
    unittest.main()
