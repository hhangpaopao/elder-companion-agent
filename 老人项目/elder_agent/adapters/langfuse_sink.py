"""Langfuse 投影：把已有 Event 翻成 span，业务代码零改动。

为什么是 sink 而不是 @observe 装饰器：
- 埋点只有一个出口（emit_pair 里的 sink.emit），覆写 emit 就够，Loop 一行不用改；
- 装饰器侵入每个函数、卸载要改十几处，跨线程上下文还得额外处理；
- 两套 span 容易对不上账；这里与 MySQL event 表**消费同一份 Event**，配对核查照旧。

三层分工（方案 §6C）：
- MySQL `event` 表 = 审计真相源（append-only、可重放、pairing_ok 断言）；
- Langfuse = 在线投影（可视化/聚合/评测），只读不反写，挂了不影响对话；
- 两者不互为真相：event 少一条仍可审计，Langfuse 少一条仍能看其余。

三道路径兜底：
1. 未装 SDK / 未配 key / 开关关闭 → 退化为普通 EventSink，行为与接入前完全一致；
2. 上报抛错 → 吞掉并 warning，成功一次即清零；连续 3 次失败自动熔断停止上报；
3. 纯旁路，不参与任何业务判断（不改状态码、不改回复、不阻塞对话）。

API 版本：Python SDK v3 起改用 OpenTelemetry，v2 的 client.trace()/span() 已删除；
这里只写 v3+ 的 start_observation()（已按本地 5.2.0 实测签名核对参数）。
会话归组用 propagate_attributes()——5.2.0 的 span 上没有 update_trace()，
这点是实际 introspect 出来的，不靠猜。
"""

import logging
import os
from contextlib import nullcontext

from elder_agent.security.events import EventSink

log = logging.getLogger(__name__)

try:                          # 软导入：没装 SDK 项目照跑（只失去投影，不失去审计）
    from langfuse import Langfuse as _Langfuse
    from langfuse import propagate_attributes as _propagate_attributes
except Exception:             # ImportError 之外，老版本不兼容也按"未安装"处理
    _Langfuse = None
    _propagate_attributes = None

_TRUE = ("1", "true", "yes", "on")
_CLOSE_KINDS = ("end", "cancel", "error", "reject")


def env_config(environ=None):
    """从环境读开关与凭据；.env 已由 core/config.py 的 load_dotenv() 注入进程环境。"""
    env = environ if environ is not None else os.environ
    return {
        "enabled": str(env.get("LANGFUSE_ENABLED", "")).strip().lower() in _TRUE,
        "public_key": (env.get("LANGFUSE_PUBLIC_KEY") or "").strip(),
        "secret_key": (env.get("LANGFUSE_SECRET_KEY") or "").strip(),
        "host": (env.get("LANGFUSE_BASE_URL") or env.get("LANGFUSE_HOST") or "").strip(),
    }


def _session_scope(session_id, elder_id):
    """把 session_id/user_id 挂到本次 span 上（Langfuse 用它做 Sessions 分组）。

    没装 SDK 或版本不认这些参数时退化为 nullcontext，绝不影响主流程。
    """
    if _propagate_attributes is None or not session_id:
        return nullcontext()
    try:
        return _propagate_attributes(session_id=session_id, user_id=elder_id or None)
    except Exception:
        return nullcontext()


class LangfuseSink(EventSink):
    """EventSink 的投影版：内存事件池照旧，额外把每条 Event 转发成 span。"""

    def __init__(self, public_key="", secret_key="", host="", client=None, breaker=None):
        super().__init__()
        self.available = False
        self.reason = ""
        self.degraded = 0
        self._spans = {}          # tool_call_id -> 未闭合 span
        self._trace_ids = {}      # session_id -> trace_id（会话内复用，一轮对话一个 trace）
        # A-04：sink 每轮新建，熔断计数不能跟着实例走（否则永远攒不到 3 次）。
        # 生产路径由 build_sink 注入共享 breaker；测试直接构造时各自独立，互不污染。
        self._breaker = breaker if breaker is not None else {
            "fails": 0, "open": False, "reason": ""}
        self._client = client or self._connect(public_key, secret_key, host)
        if client is not None:
            self.available = True
            self.reason = "已挂载（外部注入客户端）"

    def _connect(self, public_key, secret_key, host):
        if _Langfuse is None:
            self.reason = "未安装 langfuse SDK（pip install langfuse）"
            return None
        if not (public_key and secret_key):
            self.reason = "未配置 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY"
            return None
        kwargs = {"public_key": public_key, "secret_key": secret_key}
        if host:
            kwargs["host"] = host
        try:
            client = _Langfuse(**kwargs)
        except Exception as exc:
            self.reason = "客户端初始化失败：%s: %s" % (type(exc).__name__, exc)
            return None
        self.available = True
        self.reason = "已挂载（%s）" % (host or "cloud")
        return client

    # ---------- 唯一入口 ----------

    def emit(self, **kwargs):
        super().emit(**kwargs)          # 内存池 / 落库 / 配对核查全部不受影响
        if not self.available or self._breaker["open"]:
            return
        try:
            touched = self._forward(kwargs)
            if touched:                 # 只有真的调通 SDK 才算成功，清掉失败计数
                self._breaker["fails"] = 0
                self.degraded = 0
        except Exception as exc:        # 观测失败绝不冒泡到业务
            self._breaker["fails"] += 1
            self.degraded = self._breaker["fails"]
            log.warning("Langfuse 上报失败（连续第 %d 次），本次降级为本地 event：%s",
                        self.degraded, exc)
            if self._breaker["fails"] >= 3:
                self._breaker["open"] = True
                self._breaker["reason"] = "%s: %s" % (type(exc).__name__, exc)
                self.available = False
                self.reason = "连续上报失败已熔断：%s" % self._breaker["reason"]

    # ---------- Event → span ----------

    def _forward(self, ev):
        """返回是否真的调了 SDK；空操作返回 False（不当成上报成功）。"""
        kind = ev.get("kind")
        if kind == "start":
            return self._open_span(ev)
        if kind in _CLOSE_KINDS:
            return self._close_span(ev)
        if kind == "usage":
            return self._usage(ev)
        return False                   # 未定义的 kind 不猜语义，避免编出假 span

    def _open_span(self, ev):
        detail = ev.get("detail") or ""
        name = (detail.split(" | ")[0] or "span").strip()
        meta = {
            "session_id": ev.get("session_id", ""),
            "elder_id": ev.get("elder_id", ""),
            "tool_call_id": ev.get("tool_call_id", ""),
            "detail": detail,
        }
        kwargs = {
            "name": name,
            # 模型生成单独标成 generation，Langfuse 才会算 token/成本
            "as_type": "generation" if name == "loop.generate" else "span",
            "metadata": meta,
        }
        trace_id = self._trace_id(ev.get("session_id", ""))
        if trace_id:
            kwargs["trace_context"] = {"trace_id": trace_id}
        # 会话归组必须在 span 创建时挂上：5.2.0 的 span 没有 update_trace()，
        # 官方口径就是 propagate_attributes 上下文管理器（实测签名，见 README 记录）
        with _session_scope(ev.get("session_id", ""), ev.get("elder_id", "")):
            span = self._client.start_observation(**kwargs)
        self._spans[ev.get("tool_call_id", "")] = span
        return True

    def _close_span(self, ev):
        span = self._spans.pop(ev.get("tool_call_id", ""), None)
        if span is None:               # 没有对应 start（如进程中断后补发）→ 不造假 span
            return False
        detail = ev.get("detail") or ""
        out = {"detail": detail}
        elapsed_ns = ev.get("elapsed_ns")
        if isinstance(elapsed_ns, int):
            out["elapsed_ms"] = round(elapsed_ns / 1e6, 3)
        if ev.get("kind") == "end":
            span.update(output=out)
        else:                          # cancel / error / reject：如实标 ERROR，不记成正常完成
            try:
                span.update(output=out, level="ERROR", status_message=detail)
            except TypeError:          # SDK 版本差异：不认 status_message 就只标 level
                span.update(output=out, level="ERROR")
        span.end()
        return True

    def _usage(self, ev):
        span = self._spans.get(ev.get("tool_call_id", ""))
        if span is None:               # usage 事件必须在 generate span 闭合前到达
            return False
        usage = {}
        if ev.get("prompt_tokens") is not None:
            usage["input_tokens"] = int(ev["prompt_tokens"])
        if ev.get("completion_tokens") is not None:
            usage["output_tokens"] = int(ev["completion_tokens"])
        if not usage:
            return False
        span.update(usage_details=usage)
        return True

    def _trace_id(self, session_id):
        """同一会话复用一个 trace_id：一轮对话的多步 span 落在同一条 trace 上。"""
        if session_id in self._trace_ids:
            return self._trace_ids[session_id]
        trace_id = None
        create = getattr(self._client, "create_trace_id", None)
        if callable(create):
            try:
                trace_id = create(seed=session_id or "unknown-session")
            except Exception:
                trace_id = None          # 拿不到就让 SDK 自己生成，不因此中断上报
        self._trace_ids[session_id] = trace_id
        return trace_id

    def flush(self):
        """短生命周期进程退出前调用；服务常驻时由 SDK 后台线程自动发。"""
        if not self.available or self._client is None:
            return
        try:
            self._client.flush()
        except Exception as exc:
            log.warning("Langfuse flush 失败（不影响已落库的 event）：%s", exc)

    def auth_check(self):
        """校验凭据是否真的可用（一次 HTTP 请求）；未接入时返回 False，不抛错。"""
        if not self.available or self._client is None:
            return False
        try:
            return bool(self._client.auth_check())
        except Exception as exc:
            self.reason = "鉴权失败：%s: %s" % (type(exc).__name__, exc)
            return False


# 进程级共享：sink 每轮新建（A-04 并发隔离），客户端与熔断状态必须跨轮复用，
# 否则每轮都新建 SDK 客户端（泄漏后台线程），熔断也永远攒不到 3 次。
_SHARED_BREAKER = {"fails": 0, "open": False, "reason": ""}
_CLIENT_CACHE = {"key": None, "client": None}


def build_sink(environ=None):
    """按环境开关选 sink：默认关（纯内存 EventSink），显式开启才挂投影。"""
    conf = env_config(environ)
    if not conf["enabled"]:
        return EventSink()
    if _SHARED_BREAKER["open"]:
        log.warning("Langfuse 已熔断，本轮不挂载：%s", _SHARED_BREAKER["reason"])
        return EventSink()

    key = (conf["public_key"], conf["secret_key"], conf["host"])
    cached = _CLIENT_CACHE["client"] if _CLIENT_CACHE["key"] == key else None
    sink = LangfuseSink(conf["public_key"], conf["secret_key"], conf["host"],
                        client=cached, breaker=_SHARED_BREAKER)
    if sink.available and cached is None and sink._client is not None:
        _CLIENT_CACHE["key"] = key
        _CLIENT_CACHE["client"] = sink._client
        sink.reason = "已挂载（%s）" % (conf["host"] or "cloud")
    if not sink.available:
        log.info("Langfuse 已开启但不可用，降级为本地 event：%s", sink.reason)
    return sink
