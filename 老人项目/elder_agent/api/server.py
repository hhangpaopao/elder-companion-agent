"""Python Agent 内部服务（端口 8100）——**不面向浏览器，只给 Java 业务层调用**。

架构（Java + Python 分工）：
- **Java（8080）**：身份签发/校验、老人档案与在住状态（真源）、三页面与静态资源、
  周期报告状态机、按角色裁剪数据；
- **Python（8100，本文件）**：对话 Loop、记忆、混合检索、信号抽取、日报计算、
  周期报告内容草拟、预警产生。

防绕过（纵深防御，方案 §2.3）：
- 所有请求必须带 `X-Agent-Key`（内网共享密钥），否则 401；
- 必须带 `X-Claim`（base64 JSON，Java 验签后透传的 claim），Python 再跑一次
  在住闸/越权闸/角色校验——**不是信任 Java，而是两层都校验**，防内网直连绕过边界；
- 本进程不提供任何页面，也不做登录。

边界：未接 MySQL/ES/Qdrant/千问；召回两路是内存子串替身；模型回复是占位文本。
"""

import argparse
import base64
import json
import logging
import mimetypes
import os
import time
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import elder_agent.adapters.adapters as adapters
from elder_agent.core.config import load_config
from elder_agent.core.logger import reset_session, set_session
from elder_agent.services.demo_service import DemoService
from elder_agent.security.identity import TokenError
from elder_agent.utils.quality_eval import QUALITY_LOG

log = logging.getLogger("elder_agent.server")

DEV_AGENT_KEY = "dev-agent-key-not-for-production"
ROUTES_GET = ("/agent/health", "/agent/messages", "/agent/dashboard", "/agent/alerts",
              "/agent/audit/pairing", "/agent/memory/candidates",
              "/agent/care/candidates",
              "/agent/quality/cases", "/agent/quality/summary",
              "/agent/quality/report")
ROUTES_POST = ("/agent/chat", "/agent/report/draft", "/agent/signal/confirm",
               "/agent/alerts/resolve", "/agent/proactive/plan",
               "/agent/proactive/deliver",
               "/agent/memory/candidate/confirm", "/agent/memory/delete",
               "/agent/memory/distill", "/agent/quality/submit")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ElderAgentPy/1.0"

    def log_message(self, fmt, *args):
        # 走日志系统（含文件），不再只 print 到终端。
        # 注意：BaseHTTPRequestHandler 默认会把 **query string** 打进这条消息；
        # 我们的请求体可能含对话原文，query 里只放 elder_id 等 ID，不含正文。
        log.info("%s", fmt % args)

    # ---------- 基础 ----------

    def _json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        key = self.headers.get("X-Agent-Key", "")
        if not key or key != self.server.agent_key:
            raise TokenError("X-Agent-Key 缺失或不匹配（拒绝内网直连绕过）")
        raw = self.headers.get("X-Claim", "")
        if not raw:
            raise TokenError("缺少 X-Claim（Java 验签后应透传 claim）")
        try:
            padded = raw + "=" * (-len(raw) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise TokenError("X-Claim 解析失败：%s" % exc)
        if not isinstance(claims, dict):
            raise TokenError("X-Claim 不是对象")
        return claims

    def _raw_body(self):
        """把请求体读成原始字节。

        必须在**进路由之前**读，不是懒读：HTTP/1.1 keep-alive 下，如果某个分支
        （404 未知路径、401 鉴权失败）提前返回而没读 body，残留字节会被当成
        下一个请求的请求行，服务端回 501 Unsupported method，连接就废了。
        这个错位实测发生过（Java 连续两次 POST，第一次 404，第二次必 501）。
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    @staticmethod
    def _parse_body(raw):
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _query(self):
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items() if v}

    def _handle(self, fn, session_id=""):
        # session 标识优先级：请求体 session_id（Java 透传，一次对话一个）>
        # X-Claim 的 elder_id（兜底，用于非 chat 请求）。
        # 只取 ID 字段，绝不取 text 等正文；白名单校验在 set_session 内。
        sid = session_id or ""
        if not sid:
            raw_claim = self.headers.get("X-Claim", "")
            if raw_claim:
                try:
                    claims = json.loads(base64.urlsafe_b64decode(
                        raw_claim + "=" * (-len(raw_claim) % 4)).decode("utf-8"))
                    if isinstance(claims, dict):
                        sid = str(claims.get("elder_id") or claims.get("role") or "")
                except Exception:
                    pass
        token = set_session(sid)

        try:
            fn()
        except TokenError as exc:
            log.warning("拒绝未授权请求：%s", exc)
            self._json({"error": str(exc), "type": "TokenError"}, 401)
        except PermissionError as exc:
            log.warning("越权被拦截：%s", exc)
            self._json({"error": str(exc), "type": "PermissionError"}, 403)
        except KeyError as exc:
            self._json({"error": "未找到：%s" % exc.args[0], "type": "NotFound"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc), "type": "BadRequest"}, 400)
        except adapters.AdapterError as exc:
            log.error("下游适配器失败：%s", exc)
            self._json({"error": str(exc), "type": "AdapterError"}, 502)
        except Exception as exc:
            # 只记异常类型和消息，不记请求体（可能含老人对话原文）
            log.exception("请求处理失败：%s: %s", type(exc).__name__, exc)
            self._json({"error": "%s: %s" % (type(exc).__name__, exc),
                        "type": type(exc).__name__}, 500)
        finally:
            reset_session(token)

    # ---------- 路由 ----------

    def do_GET(self):
        path = urlparse(self.path).path

        def run():
            if path == "/agent/health":
                return self._json({
                    "ok": True,
                    "service": "python-agent",
                    "mode": self.server.service.cfg.mode,
                    "elders": len(self.server.service.elders),
                    "llm": self.server.service.llm_label(),
                    "banner": self.server.service.banner(),
                })
            if path not in ROUTES_GET:
                return self._json({"error": "未知路径：%s" % path}, 404)
            claims = self._guard()
            q = self._query()
            svc = self.server.service
            elder_id = q.get("elder_id") or claims.get("elder_id")
            if path == "/agent/messages":
                return self._json(svc.elder_page(claims, elder_id))
            if path == "/agent/dashboard":
                data = svc.reviewer_dashboard(claims, elder_id, q.get("date"))
                data.pop("reports", None)        # 报告状态机归 Java，Python 不掺和
                return self._json(data)
            if path == "/agent/audit/pairing":
                return self._json(svc.audit_pairing(claims, q.get("date"),
                                                    q.get("elder_id")))
            if path == "/agent/memory/candidates":
                return self._json(svc.memory_candidates(
                    claims, elder_id, q.get("status", "pending")))
            if path == "/agent/care/candidates":
                return self._json(svc.care_candidates(
                    claims, elder_id, q.get("date")))
            if path == "/agent/quality/cases":
                return self._json(svc.quality_cases(
                    claims, elder_id, extract=q.get("extract") in ("1", "true", "True"),
                    limit=int(q.get("limit", 10))))
            if path == "/agent/quality/summary":
                return self._json(svc.quality_summary(claims, elder_id))
            if path == "/agent/quality/report":
                return self._json(svc.quality_report(claims, elder_id))
            return self._json({"alerts": [a for a in
                                          svc.storage.list_alerts(elder_id)]})

        self._handle(run)

    def do_POST(self):
        path = urlparse(self.path).path
        raw = self._raw_body()      # 无条件先读完：见 _raw_body 的说明
        body = self._parse_body(raw) if raw else {}
        # 只把 session_id 字段交给日志层；text 等正文留在闭包里，不进 _handle
        session_id = str(body.get("session_id") or "") if isinstance(body, dict) else ""

        def run():
            if path not in ROUTES_POST:
                return self._json({"error": "未知路径：%s" % path}, 404)
            claims = self._guard()
            svc = self.server.service
            if path == "/agent/chat":
                return self._json(svc.elder_send(
                    claims, body.get("text", ""), session_id=body.get("session_id")))
            if path == "/agent/report/draft":
                return self._json(svc.reviewer_draft(
                    claims, body.get("elder_id") or claims.get("elder_id")))
            if path == "/agent/signal/confirm":
                return self._json(svc.reviewer_confirm_signal(
                    claims, body.get("signal_id", ""), body.get("confirmed", True)))
            if path == "/agent/proactive/plan":
                return self._json(svc.proactive_plan(
                    claims, body.get("elder_id"), body.get("now"),
                    force=bool(body.get("force"))))
            if path == "/agent/proactive/deliver":
                return self._json(svc.proactive_deliver(
                    claims, body.get("elder_id"), body.get("text", "")))
            if path == "/agent/memory/candidate/confirm":
                return self._json(svc.memory_confirm(
                    claims, body.get("candidate_id", ""), body.get("confirmed", True)))
            if path == "/agent/memory/delete":
                return self._json(svc.memory_delete(
                    claims, body.get("memory_id", ""), body.get("reason", "")))
            if path == "/agent/memory/distill":
                return self._json(svc.memory_distill(
                    claims, body.get("elder_id") or claims.get("elder_id"),
                    body.get("date")))
            if path == "/agent/quality/submit":
                return self._json(svc.quality_submit(
                    claims, body.get("sample_id", ""), body.get("rater", ""),
                    body.get("scores", {}), body.get("comment", ""),
                    body.get("prompt_version", "")))
            return self._json(svc.reviewer_resolve_alert(
                claims, body.get("alert_id", ""), body.get("status", "resolved")))

        self._handle(run, session_id=session_id)


def build_server(host="127.0.0.1", port=8100, service=None, log_dir=None):
    # 幂等初始化：main() 会带 --log-dir 先调一次；测试直接 build_server 也能有日志。
    from elder_agent.core.logger import setup
    setup(base_dir=log_dir)

    key = os.environ.get("AGENT_KEY") or DEV_AGENT_KEY
    if not os.environ.get("AGENT_KEY"):
        log.warning("AGENT_KEY 未配置，使用固定演示密钥；real 环境必须配共享密钥。")
    httpd = ThreadingHTTPServer((host, port), Handler)
    # 注入真实配置（.env → os.environ → YAML resolve），否则配了真云仍跑 mock
    httpd.service = service or DemoService(cfg=load_config(),
                                           quality_persist_path=QUALITY_LOG)
    httpd.agent_key = key
    return httpd


def main():
    parser = argparse.ArgumentParser(description="老人陪伴 Agent · Python 内核服务（内部）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--log-dir", help="日志目录（默认项目下 logs/）")
    args = parser.parse_args()
    httpd = build_server(args.host, args.port, log_dir=args.log_dir)
    log.info("Python Agent 内核已启动：http://%s:%d（只接受带 X-Agent-Key + X-Claim 的请求；不提供页面）",
             args.host, args.port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("已停止")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
