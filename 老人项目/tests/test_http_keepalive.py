"""HTTP 连接复用回归：404 / 401 之后同一连接上的请求不能被残留 body 污染。

实测缺陷（2026-12-02 定位）：POST 未知路径时请求体没被读掉，keep-alive 下
第二个请求的请求行变成 `{"elder_id":"E002"}POST /agent/proactive/plan HTTP/1.1`，
服务端直接回 501 Unsupported method，然后整条连接作废。
Java 用 RestTemplate 复连接，一次 404 之后所有请求都会这样错位，
现象看起来像「Python 挂了」，实际是协议错位。

同时也验证 401 分支（鉴权失败提前返回）不会留下同样的问题。
"""

import http.client
import json
import threading
import unittest

from elder_agent.api import server as srv
from elder_agent.services.demo_service import DemoService


class KeepAliveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = srv.build_server("127.0.0.1", 0, service=DemoService())
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def _get_health_on(self, conn):
        conn.request("GET", "/agent/health")
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, body

    def test_second_request_survives_404(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/agent/unknown", body=json.dumps({"elder_id": "E002"}),
                         headers={"Content-Type": "application/json"})
            first = conn.getresponse()
            self.assertEqual(first.status, 404)
            first.read()

            status, body = self._get_health_on(conn)
            self.assertEqual(status, 200, "404 之后同连接的下一个请求被污染了")
            self.assertTrue(json.loads(body.decode("utf-8"))["ok"])
        finally:
            conn.close()

    def test_second_request_survives_401(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/agent/chat", body=json.dumps({"text": "在吗"}),
                         headers={"Content-Type": "application/json",
                                  "X-Agent-Key": "wrong-key"})
            first = conn.getresponse()
            self.assertEqual(first.status, 401)
            first.read()

            status, body = self._get_health_on(conn)
            self.assertEqual(status, 200, "401 之后同连接的下一个请求被污染了")
            self.assertTrue(json.loads(body.decode("utf-8"))["ok"])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
