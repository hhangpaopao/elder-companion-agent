"""埋点最小骨架（方案 §6C 五条纪律的 D1 落地）。

固化五条里的可代码化部分：
1. 统一入口：所有工具调用走 emit_pair()，start 在入口前、end 在 finally 发；
2. 共享标识：start/end/error/cancel 共享 tool_call_id + session_id + elder_id；
3. 断线补 cancel：context manager 的 __exit__ 保证异常路径也发 end/cancel；
4. 记原始事实：detail 记工具名/参数/失败类型，不记结论；耗时用 perf_counter_ns；
5. 配对核查：pairing_ok() 断言 start 数 == end 数 + cancel 数（A8）。

D1 只发到内存列表；接 MySQL event 表是 real 模式的事。
"""

import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field

from elder_agent.schema.models import Event

# 工具调用日志：只记工具名 / 调用 ID / 耗时 / 失败类型，不记参数与对话原文。
# 前缀统一 tool.，便于在满屏 HTTP 访问行里 grep 出工具链路。
log = logging.getLogger("elder_agent.events")


@dataclass
class EventSink:
    """内存事件池；D1 用，real 模式替换为写 MySQL 的适配器。"""
    events: list = field(default_factory=list)
    _open: dict = field(default_factory=dict)   # tool_call_id -> (start_ns, session_id, elder_id, tool_name)

    def emit(self, **kwargs):
        # 统一补写入时刻：按天聚合 token / 审计排障都要它，调用方不必每处记得传
        if not kwargs.get("created_at"):
            kwargs["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.events.append(Event(**kwargs))

    def mark_open(self, tool_call_id, start_ns, session_id, elder_id, tool_name):
        self._open[tool_call_id] = (start_ns, session_id, elder_id, tool_name)

    def mark_closed(self, tool_call_id):
        self._open.pop(tool_call_id, None)

    def interrupt(self, reason="interrupt"):
        """中断时给所有未闭合 span 补 cancel（§6C 第3条：57 个未闭合 start 的教训）。

        补的是 cancel 不是丢弃——配对核查仍成立；已闭合的不重复补。
        返回补发的 tool_call_id 列表，便于断言。
        """
        patched = []
        for cid, (start_ns, sid, eid, name) in list(self._open.items()):
            elapsed_ns = time.perf_counter_ns() - start_ns
            self.emit(
                event_id="%s-cancel" % cid,
                tool_call_id=cid,
                session_id=sid,
                elder_id=eid,
                kind="cancel",
                detail="%s | interrupt:%s" % (name, reason),
                elapsed_ns=elapsed_ns,
            )
            log.warning("tool.cancel tool=%s call=%s elapsed_ms=%.3f fail=interrupt:%s",
                        name, cid, elapsed_ns / 1e6, reason)
            patched.append(cid)
        self._open.clear()
        return patched


# 进程唯一前缀：只靠进程内自增序号时，服务重启序号归零，
# 新会话的 event_id / alert_id 会与旧记录主键冲突，被 INSERT IGNORE 静默丢掉。
# 6 位十六进制 = 1677 万种，进程数极少，碰撞概率可忽略；同时保留可读的步骤名。
_PROC_TAG = uuid.uuid4().hex[:6]


def new_call_id(prefix="call"):
    """生成唯一 tool_call_id：进程前缀 + 进程内自增序号。

    不能只用序号（重启归零撞主键），也不直接用 uuid（回放时看不出是哪一步）。
    """
    new_call_id._seq += 1
    return "%s-%s-%06d" % (prefix, _PROC_TAG, new_call_id._seq)


new_call_id._seq = 0


@contextmanager
def emit_pair(sink, tool_call_id, session_id, elder_id, tool_name, detail=""):
    """工具调用埋点上下文：正常/报错都闭合 span，异常路径发 cancel 并重抛。

    同步写工具级日志：start/end 自带墙钟时间戳（起止一眼可见），
    end/cancel 额外带 elapsed_ms（perf_counter_ns 单调时钟的精确耗时）。
    只记工具名 / 调用 ID / 耗时 / 失败类型，不记参数与对话原文。
    """
    start_ns = time.perf_counter_ns()
    sink.emit(
        event_id="%s-start" % tool_call_id,
        tool_call_id=tool_call_id,
        session_id=session_id,
        elder_id=elder_id,
        kind="start",
        detail="%s | %s" % (tool_name, detail),
    )
    log.info("tool.start tool=%s call=%s", tool_name, tool_call_id)
    if hasattr(sink, "mark_open"):
        sink.mark_open(tool_call_id, start_ns, session_id, elder_id, tool_name)
    try:
        yield
    except Exception as exc:
        elapsed_ns = time.perf_counter_ns() - start_ns
        sink.emit(
            event_id="%s-cancel" % tool_call_id,
            tool_call_id=tool_call_id,
            session_id=session_id,
            elder_id=elder_id,
            kind="cancel",
            detail="%s | %s: %s" % (tool_name, type(exc).__name__, exc),
            elapsed_ns=elapsed_ns,
        )
        log.warning("tool.cancel tool=%s call=%s elapsed_ms=%.3f fail=%s",
                    tool_name, tool_call_id, elapsed_ns / 1e6, type(exc).__name__)
        raise
    else:
        elapsed_ns = time.perf_counter_ns() - start_ns
        sink.emit(
            event_id="%s-end" % tool_call_id,
            tool_call_id=tool_call_id,
            session_id=session_id,
            elder_id=elder_id,
            kind="end",
            detail="%s | ok" % tool_name,
            elapsed_ns=elapsed_ns,
        )
        log.info("tool.end tool=%s call=%s elapsed_ms=%.3f status=ok",
                 tool_name, tool_call_id, elapsed_ns / 1e6)
    finally:
        if hasattr(sink, "mark_closed"):
            sink.mark_closed(tool_call_id)


def pairing_ok(events):
    """配对核查（A8）：每个 tool_call_id 的 start 数 == end 数 + cancel 数。"""
    by_id = {}
    for ev in events:
        bucket = by_id.setdefault(ev.tool_call_id, {"start": 0, "end": 0, "cancel": 0})
        if ev.kind in bucket:
            bucket[ev.kind] += 1
    for call_id, counts in by_id.items():
        if counts["start"] != counts["end"] + counts["cancel"]:
            return False, call_id, counts
    return True, None, None
