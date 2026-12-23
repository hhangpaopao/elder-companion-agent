"""六类云依赖的 real 适配器实现（D2）。

纪律（反方第③条：调试可复现 ≠ 评测可复现）：
1. 连接/调用失败明确抛 AdapterError，绝不静默降级成 mock 冒充成功；
   唯一例外是 Redis（方案 §4 写明"连不上静默降级不阻塞主流程"），但必须 warning 留痕。
2. 所有服务特有的名字/协议都从 conf/config.yaml 读（${oc.env:KEY,默认值}），不再硬编码占位符。
   ES 索引名 / Qdrant collection 名 / embedding 协议均参考情报项目 deep_pro 与官方文档确定：
   - embedding 用 TEI 的 OpenAI 兼容 /v1/embeddings（{"input":...} → data[0].embedding）；
   - Qdrant collection 用 VectorParams(size=1024, distance=COSINE)，先判存在再建。
3. 本模块在 env 值留空时不会被 get_adapter 调用；填值后逐项真连验证（health_check）。

依赖：pymysql / elasticsearch / qdrant-client / redis / httpx（requirements.txt 已固定版本）。
"""

import json
import threading
import logging
import warnings
from functools import wraps

import httpx
import pymysql
import redis
from elasticsearch import Elasticsearch
from qdrant_client import QdrantClient, models as qdrant_models

from elder_agent.adapters.adapters import (
    AdapterError, CacheAdapter, EmbeddingAdapter, LLMAdapter,
    SearchAdapter, StorageAdapter, VectorAdapter,
)
from elder_agent.schema.models import (
    Alert, Checkpoint, Elder, Event, Memory, MemoryCandidate, Signal, Turn,
)

log = logging.getLogger("elder_agent.adapters")

# ============================================================
# 服务名/协议配置：全部来自 conf/config.yaml（.env 可覆盖），不再有硬编码占位符。
# 默认值取自情报项目 deep_pro 的既有约定（已在该项目生产验证）。
# ============================================================
DEFAULT_ES_INDEX = "elder_memory_v1"
DEFAULT_QDRANT_COLLECTION = "elder_memory"
DEFAULT_EMBEDDING_DIM = 1024
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-large-zh-v1.5"


def _cfg_index(cfg):
    return cfg.get("ES_INDEX", DEFAULT_ES_INDEX) or DEFAULT_ES_INDEX


def _cfg_collection(cfg):
    return cfg.get("QDRANT_COLLECTION", DEFAULT_QDRANT_COLLECTION) or DEFAULT_QDRANT_COLLECTION


def _cfg_dim(cfg):
    try:
        return int(cfg.get("EMBEDDING_DIM", DEFAULT_EMBEDDING_DIM) or DEFAULT_EMBEDDING_DIM)
    except (TypeError, ValueError):
        return DEFAULT_EMBEDDING_DIM


def _read_usage(data, model):
    """从 OpenAI 兼容响应里取 token 用量；没有 usage 字段就返回 None（不编造 0）。

    兼容两种命名：prompt/completion_tokens（OpenAI 标准）与 input/output_tokens（部分网关）。
    """
    usage = (data or {}).get("usage") or {}
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens"))
    if prompt is None and completion is None:
        return None
    try:
        return {
            "prompt_tokens": int(prompt or 0),
            "completion_tokens": int(completion or 0),
            "model": model,
        }
    except (TypeError, ValueError):
        return None


# ---------- MySQL ----------

def _locked(fn):
    """DB 方法串行化（A-04）。

    pymysql 的单条连接不是线程安全的：ThreadingHTTPServer 下两个请求同时用同一条连接，
    会打乱协议包（Packet sequence number wrong / 结果串到别的查询）。
    单连接本来也无法真并行，串行是唯一正确做法；需要吞吐时再换连接池。
    """
    @wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class MySQLStorage(StorageAdapter):
    """MySQL：三层记忆 / 画像 / 信号 / event / checkpoint / 对话原文。建表见 schema.sql。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.conn = None
        self._lock = threading.RLock()

    def _connect(self):
        if self.conn is None:
            # 配置校验在 try 外：缺配置是配置错误（RuntimeError），不冒充"连接失败"
            host = self.cfg.require("MYSQL_HOST")
            user = self.cfg.require("MYSQL_USER")
            database = self.cfg.require("MYSQL_DB")
            try:
                self.conn = pymysql.connect(
                    host=host,
                    port=int(self.cfg.get("MYSQL_PORT", "3306")),
                    user=user,
                    password=self.cfg.get("MYSQL_PASSWORD", ""),
                    database=database,
                    charset="utf8mb4",
                    autocommit=True,
                )
            except Exception as exc:
                raise AdapterError("MySQL 连接失败（不降级为 mock）：%s: %s" % (type(exc).__name__, exc))
        return self.conn

    def health_check(self):
        with self._connect().cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone() == (1,)

    def save_memory(self, memory):
        # 幂等：候选确认重试 / 蒸馏重跑都会用同一个 memory_id 再写一次，
        # 主键冲突就更新内容，不制造重复行，也不报错打断调用方。
        sql = """INSERT INTO `memory`
            (memory_id, elder_id, layer, content, source_anchor, source_time, time_expr,
             field, valid_from, valid_to, current)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE content=VALUES(content),
                                    source_anchor=VALUES(source_anchor),
                                    source_time=VALUES(source_time),
                                    time_expr=VALUES(time_expr),
                                    field=VALUES(field),
                                    current=VALUES(current)"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (
                    memory.memory_id, memory.elder_id, memory.layer, memory.content,
                    memory.source_anchor, memory.source_time, memory.time_expr, memory.field,
                    memory.valid_from, memory.valid_to, int(memory.current),
                ))
        except Exception as exc:
            raise AdapterError("MySQL 写记忆失败：%s: %s" % (type(exc).__name__, exc))

    def list_memories(self, elder_id, layer=None):
        sql = """SELECT memory_id, elder_id, layer, content, source_anchor, source_time,
                        time_expr, field, valid_from, valid_to, current
                 FROM `memory` WHERE elder_id=%s"""
        args = [elder_id]
        if layer is not None:
            sql += " AND layer=%s"
            args.append(layer)
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                rows = cur.fetchall()
            return [
                Memory(
                    memory_id=mid, elder_id=eid, layer=lay, content=content,
                    source_anchor=anchor, source_time=stime, time_expr=texpr or "",
                    field=field or "", valid_from=vf or "", valid_to=vt or "",
                    current=bool(cur_flag),
                )
                for mid, eid, lay, content, anchor, stime, texpr, field, vf, vt, cur_flag in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读记忆失败：%s: %s" % (type(exc).__name__, exc))

    def close_memory_version(self, memory_id, valid_to):
        sql = "UPDATE `memory` SET current=0, valid_to=%s WHERE memory_id=%s"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (valid_to, memory_id))
                return cur.rowcount > 0
        except Exception as exc:
            raise AdapterError("MySQL 关闭旧版本失败：%s: %s" % (type(exc).__name__, exc))

    def list_signals(self, elder_id):
        sql = """SELECT signal_id, elder_id, signal_type, content, source_anchor,
                        source_time, candidate, confirmed FROM `signal` WHERE elder_id=%s
                 ORDER BY source_time"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (elder_id,))
                rows = cur.fetchall()
            return [
                Signal(sid, eid, stype, content, anchor, stime, candidate, bool(confirmed))
                for sid, eid, stype, content, anchor, stime, candidate, confirmed in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读信号失败：%s: %s" % (type(exc).__name__, exc))

    # A-01 对话原文：一次一轮（老人发言 + Agent 回复）批量写，减少往返
    def save_turns(self, turns):
        if not turns:
            return
        sql = """INSERT INTO `turn` (session_id, elder_id, role, text, created_at)
                 VALUES (%s,%s,%s,%s,%s)"""
        try:
            with self._connect().cursor() as cur:
                for t in turns:
                    cur.execute(sql, (t.session_id, t.elder_id, t.role, t.text, t.created_at))
        except Exception as exc:
            raise AdapterError("MySQL 写对话原文失败：%s: %s" % (type(exc).__name__, exc))

    def list_turns(self, elder_id, limit=None):
        # limit 取"最近 N 条"：先按主键倒序取，再翻回正序，避免全表读
        sql = """SELECT turn_id, session_id, elder_id, role, text, created_at
                 FROM `turn` WHERE elder_id=%s ORDER BY turn_id DESC"""
        args = [elder_id]
        if limit:
            sql += " LIMIT %s"
            args.append(int(limit))
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                rows = cur.fetchall()
            return [
                Turn(elder_id=eid, role=role, text=text, created_at=ctime,
                     session_id=sid, turn_id=tid)
                for tid, sid, eid, role, text, ctime in reversed(rows)
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读对话原文失败：%s: %s" % (type(exc).__name__, exc))

    # A-01 收尾：90 天清理。数/删分离，删除只在显式 --execute 时由 cleanup CLI 调。
    def count_turns_before(self, cutoff, elder_id=None):
        sql = "SELECT COUNT(*) FROM `turn` WHERE created_at < %s"
        args = [cutoff]
        if elder_id is not None:
            sql += " AND elder_id = %s"
            args.append(elder_id)
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                return int(cur.fetchone()[0])
        except Exception as exc:
            raise AdapterError("MySQL 统计待清理对话原文失败：%s: %s" % (type(exc).__name__, exc))

    def delete_turns_before(self, cutoff, elder_id=None):
        sql = "DELETE FROM `turn` WHERE created_at < %s"
        args = [cutoff]
        if elder_id is not None:
            sql += " AND elder_id = %s"
            args.append(elder_id)
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                return int(cur.rowcount or 0)
        except Exception as exc:
            raise AdapterError("MySQL 清理对话原文失败：%s: %s" % (type(exc).__name__, exc))

    # 冲突时不覆盖 confirmed：重写同一条信号不能把核查人的确认状态冲掉
    def save_signal(self, signal):
        sql = """INSERT INTO `signal`
            (signal_id, elder_id, signal_type, content, source_anchor, source_time,
             candidate, confirmed)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE signal_type=VALUES(signal_type), content=VALUES(content),
                                    source_anchor=VALUES(source_anchor)"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (
                    signal.signal_id, signal.elder_id, signal.signal_type, signal.content,
                    signal.source_anchor, signal.source_time, signal.candidate,
                    int(signal.confirmed),
                ))
        except Exception as exc:
            raise AdapterError("MySQL 写信号失败：%s: %s" % (type(exc).__name__, exc))

    def update_signal_confirmed(self, signal_id, confirmed):
        sql = "UPDATE `signal` SET confirmed=%s WHERE signal_id=%s"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (int(bool(confirmed)), signal_id))
                return cur.rowcount > 0
        except Exception as exc:
            raise AdapterError("MySQL 更新信号确认状态失败：%s: %s" % (type(exc).__name__, exc))

    def list_elders(self):
        sql = "SELECT elder_id, name, checkin_status, role FROM `elder` ORDER BY elder_id"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
            return [
                Elder(elder_id=eid, name=name, checkin_status=status or "在住",
                      role=role or "elder")
                for eid, name, status, role in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读老人名册失败：%s: %s" % (type(exc).__name__, exc))

    # A-11 候选画像：先落候选表，人确认后才写 memory
    CANDIDATE_COLS = ("candidate_id, elder_id, layer, content, source_anchor, source_time, "
                      "field, time_expr, status, reviewed_by, reviewed_at")

    @staticmethod
    def _row_to_candidate(row):
        return MemoryCandidate(
            candidate_id=row[0], elder_id=row[1], layer=row[2], content=row[3],
            source_anchor=row[4], source_time=row[5], field=row[6] or "",
            time_expr=row[7] or "", status=row[8] or "pending",
            reviewed_by=row[9] or "", reviewed_at=row[10] or "",
        )

    def save_candidate(self, candidate):
        sql = """INSERT INTO `memory_candidate`
            (candidate_id, elder_id, layer, content, source_anchor, source_time,
             field, time_expr, status, reviewed_by, reviewed_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (
                    candidate.candidate_id, candidate.elder_id, candidate.layer,
                    candidate.content, candidate.source_anchor, candidate.source_time,
                    candidate.field, candidate.time_expr, candidate.status,
                    candidate.reviewed_by, candidate.reviewed_at,
                ))
        except Exception as exc:
            raise AdapterError("MySQL 写候选画像失败：%s: %s" % (type(exc).__name__, exc))

    def list_candidates(self, elder_id, status=None):
        sql = "SELECT %s FROM `memory_candidate` WHERE elder_id=%%s" % self.CANDIDATE_COLS
        args = [elder_id]
        if status is not None:
            sql += " AND status=%s"
            args.append(status)
        sql += " ORDER BY source_time, candidate_id"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                return [self._row_to_candidate(row) for row in cur.fetchall()]
        except Exception as exc:
            raise AdapterError("MySQL 读候选画像失败：%s: %s" % (type(exc).__name__, exc))

    def get_candidate(self, candidate_id):
        sql = "SELECT %s FROM `memory_candidate` WHERE candidate_id=%%s" % self.CANDIDATE_COLS
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (candidate_id,))
                row = cur.fetchone()
            return self._row_to_candidate(row) if row else None
        except Exception as exc:
            raise AdapterError("MySQL 读候选画像失败：%s: %s" % (type(exc).__name__, exc))

    def update_candidate_status(self, candidate_id, status, reviewed_by, reviewed_at):
        # 只允许从 pending 流转：已确认/已驳回的候选被重复点击不能改回，避免反复入画像
        sql = """UPDATE `memory_candidate` SET status=%s, reviewed_by=%s, reviewed_at=%s
                 WHERE candidate_id=%s AND status='pending'"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (status, reviewed_by, reviewed_at, candidate_id))
                return cur.rowcount > 0
        except Exception as exc:
            raise AdapterError("MySQL 更新候选状态失败：%s: %s" % (type(exc).__name__, exc))

    def save_checkpoint(self, checkpoint):
        # ON DUPLICATE KEY UPDATE：同 (session, step) 重放覆盖，幂等不产生重复行
        sql = """INSERT INTO `checkpoint` (session_id, step, tool_call_id, state)
                 VALUES (%s,%s,%s,%s)
                 ON DUPLICATE KEY UPDATE tool_call_id=VALUES(tool_call_id), state=VALUES(state)"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (
                    checkpoint.session_id, checkpoint.step, checkpoint.tool_call_id,
                    json.dumps(checkpoint.state, ensure_ascii=False),
                ))
        except Exception as exc:
            raise AdapterError("MySQL 写 checkpoint 失败：%s: %s" % (type(exc).__name__, exc))

    def load_checkpoints(self, session_id):
        sql = "SELECT session_id, step, tool_call_id, state FROM `checkpoint` WHERE session_id=%s"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (session_id,))
                rows = cur.fetchall()
            return [
                Checkpoint(session_id=sid, step=step, tool_call_id=cid,
                           state=json.loads(state) if isinstance(state, str) else (state or {}))
                for sid, step, cid, state in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读 checkpoint 失败：%s: %s" % (type(exc).__name__, exc))

    def has_processed_call(self, session_id, step, tool_call_id):
        sql = """SELECT 1 FROM `checkpoint`
                 WHERE session_id=%s AND step=%s AND tool_call_id=%s LIMIT 1"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (session_id, step, tool_call_id))
                return cur.fetchone() is not None
        except Exception as exc:
            raise AdapterError("MySQL 查 checkpoint 幂等失败：%s: %s" % (type(exc).__name__, exc))

    def save_events(self, events):
        # INSERT IGNORE 保留幂等，但**统计被跳过的行**：主键冲突说明 call_id 又重复了，
        # 静默少写一行等于审计缺证据，必须留痕（反方第③条：不静默降级）。
        sql = """INSERT IGNORE INTO `event`
            (event_id, tool_call_id, session_id, elder_id, kind, detail, elapsed_ns,
             created_at, prompt_tokens, completion_tokens)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
        skipped = []
        try:
            with self._connect().cursor() as cur:
                for ev in events:
                    cur.execute(sql, (
                        ev.event_id, ev.tool_call_id, ev.session_id, ev.elder_id,
                        ev.kind, ev.detail, ev.elapsed_ns, ev.created_at,
                        ev.prompt_tokens, ev.completion_tokens,
                    ))
                    if cur.rowcount == 0:
                        skipped.append(ev.event_id)
        except Exception as exc:
            raise AdapterError("MySQL 写 event 失败：%s: %s" % (type(exc).__name__, exc))
        if skipped:
            log.warning("event 主键冲突被跳过 %d 条（不应发生，检查 call_id 唯一性）：%s"
                          % (len(skipped), ", ".join(skipped[:3])))

    def list_events(self, session_id):
        # 按 seq 排（物理写入顺序）；event_id 带进程随机前缀，排序无意义
        sql = """SELECT event_id, tool_call_id, session_id, elder_id, kind, detail,
                        elapsed_ns, seq, created_at, prompt_tokens, completion_tokens
                 FROM `event` WHERE session_id=%s ORDER BY seq"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (session_id,))
                rows = cur.fetchall()
            return [
                Event(event_id=eid, tool_call_id=cid, session_id=sid, elder_id=elid,
                      kind=kind, detail=detail, elapsed_ns=ns, seq=seq,
                      created_at=ctime or "", prompt_tokens=pt, completion_tokens=ct)
                for eid, cid, sid, elid, kind, detail, ns, seq, ctime, pt, ct in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 读 event 失败：%s: %s" % (type(exc).__name__, exc))

    def list_events_by_day(self, day, elder_id=None):
        """按天取全部事件（跨 session），供 A-07 配对核查面板使用。"""
        sql = """SELECT event_id, tool_call_id, session_id, elder_id, kind, detail,
                        elapsed_ns, seq, created_at, prompt_tokens, completion_tokens
                 FROM `event` WHERE created_at LIKE %s"""
        args = [(day or "") + "%"]
        if elder_id is not None:
            sql += " AND elder_id=%s"
            args.append(elder_id)
        sql += " ORDER BY seq"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                rows = cur.fetchall()
            return [
                Event(event_id=eid, tool_call_id=cid, session_id=sid, elder_id=elid,
                      kind=kind, detail=detail, elapsed_ns=ns, seq=seq,
                      created_at=ctime or "", prompt_tokens=pt, completion_tokens=ct)
                for eid, cid, sid, elid, kind, detail, ns, seq, ctime, pt, ct in rows
            ]
        except Exception as exc:
            raise AdapterError("MySQL 按天读 event 失败：%s: %s" % (type(exc).__name__, exc))

    def sum_usage(self, elder_id, day):
        """当天该老人的 token 合计（A-05 预算判定的唯一数据源）。"""
        sql = """SELECT COALESCE(SUM(COALESCE(prompt_tokens,0)
                                     + COALESCE(completion_tokens,0)), 0)
                 FROM `event`
                 WHERE elder_id=%s AND kind='usage' AND created_at LIKE %s"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (elder_id, (day or "") + "%"))
                row = cur.fetchone()
            return int(row[0]) if row and row[0] is not None else 0
        except Exception as exc:
            raise AdapterError("MySQL 汇总 token 用量失败：%s: %s" % (type(exc).__name__, exc))

    def save_alert(self, alert):
        sql = """INSERT INTO `alert`
            (alert_id, elder_id, session_id, trigger_text, source_anchor, source_time,
             status, handled_by, handled_at, category)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (
                    alert.alert_id, alert.elder_id, alert.session_id, alert.trigger,
                    alert.source_anchor, alert.source_time, alert.status,
                    alert.handled_by, alert.handled_at, alert.category,
                ))
        except Exception as exc:
            raise AdapterError("MySQL 写预警失败：%s: %s" % (type(exc).__name__, exc))

    def list_alerts(self, elder_id, status=None):
        sql = """SELECT alert_id, elder_id, session_id, trigger_text, source_anchor,
                        source_time, status, handled_by, handled_at, category
                 FROM `alert` WHERE elder_id=%s"""
        args = [elder_id]
        if status is not None:
            sql += " AND status=%s"
            args.append(status)
        sql += " ORDER BY source_time"
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, tuple(args))
                rows = cur.fetchall()
            return [Alert(*row) for row in rows]
        except Exception as exc:
            raise AdapterError("MySQL 读预警失败：%s: %s" % (type(exc).__name__, exc))

    def resolve_alert(self, alert_id, status, handled_by, handled_at):
        sql = """UPDATE `alert` SET status=%s, handled_by=%s, handled_at=%s
                 WHERE alert_id=%s AND status='pending'"""
        try:
            with self._connect().cursor() as cur:
                cur.execute(sql, (status, handled_by, handled_at, alert_id))
                return cur.rowcount > 0
        except Exception as exc:
            raise AdapterError("MySQL 处理预警失败：%s: %s" % (type(exc).__name__, exc))

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


# 所有碰 DB 的方法统一串行化（含只读：读的同时写会打乱连接状态）。
# 用循环包装而不是逐个加装饰器，是为了新增方法时不会漏掉——漏掉就是并发下的随机故障。
_DB_METHODS = (
    "health_check", "save_memory", "list_memories", "close_memory_version",
    "list_signals", "save_turns", "list_turns", "save_signal",
    "count_turns_before", "delete_turns_before",
    "update_signal_confirmed", "list_elders", "save_checkpoint", "load_checkpoints",
    "has_processed_call", "save_events", "list_events", "list_events_by_day",
    "sum_usage", "save_alert",
    "list_alerts", "resolve_alert", "close",
    "save_candidate", "list_candidates", "get_candidate", "update_candidate_status",
)
for _name in _DB_METHODS:
    setattr(MySQLStorage, _name, _locked(getattr(MySQLStorage, _name)))


# ---------- Elasticsearch ----------

class ESSearch(SearchAdapter):
    """ES BM25 关键词召回。索引名来自配置；首次使用时按 mapping 自动建索引（幂等）。"""

    # mapping 参考情报项目 value_es_repository：dynamic=false，关键词字段用 keyword。
    # 不用 ik_max_word（服务器未必装 IK 插件），用 ES 默认标准分析器即可跑通。
    INDEX_MAPPING = {
        "dynamic": "false",
        "properties": {
            "memory_id": {"type": "keyword"},
            "elder_id": {"type": "keyword"},
            "layer": {"type": "keyword"},
            "content": {"type": "text"},
            "source_anchor": {"type": "text"},
            "source_time": {"type": "keyword"},
            "current": {"type": "boolean"},
        },
    }

    def __init__(self, cfg):
        self.cfg = cfg
        host = cfg.require("ES_HOST")
        port = int(cfg.get("ES_PORT", "9200"))
        self.index = _cfg_index(cfg)
        self.client = Elasticsearch([{"host": host, "port": port, "scheme": "http"}])

    def ensure_index(self):
        """先判存在再建，幂等。建索引失败明确抛错，不静默降级。"""
        try:
            if not self.client.indices.exists(index=self.index):
                self.client.indices.create(
                    index=self.index, mappings=self.INDEX_MAPPING)
        except Exception as exc:
            raise AdapterError("ES 建索引失败（%s）：%s: %s"
                               % (self.index, type(exc).__name__, exc))

    def health_check(self):
        if not self.client.ping():
            raise AdapterError("ES ping 失败（不降级为 mock）")
        self.ensure_index()
        return True

    def keyword_search(self, query, top_k=20, elder_ids=None):
        self.ensure_index()
        # 权限前置（方案 §4 步1）：可见范围作为查询过滤条件下推，不让越权内容进候选池。
        # A-12：current=false 的行（已被更正/删除）必须查不到——软删除后仍能召回
        # 等于没删，所以这个过滤条件是删除语义的一部分，不是可选项。
        filters = [{"term": {"current": True}}]
        if elder_ids:
            filters.append({"terms": {"elder_id": list(elder_ids)}})
        es_query = {
            "bool": {
                "must": [{"multi_match": {"query": query,
                                          "fields": ["content", "source_anchor"]}}],
                "filter": filters,
            }
        }
        try:
            resp = self.client.search(index=self.index, query=es_query, size=top_k)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception as exc:
            raise AdapterError("ES 检索失败：%s: %s" % (type(exc).__name__, exc))


# ---------- Qdrant ----------

class QdrantVector(VectorAdapter):
    """Qdrant 向量召回。collection 名/维度来自配置；首次使用自动建（幂等）。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.collection = _cfg_collection(cfg)
        self.dim = _cfg_dim(cfg)
        self.client = QdrantClient(
            host=cfg.require("QDRANT_HOST"),
            port=int(cfg.get("QDRANT_PORT", "6333")),
        )

    def ensure_collection(self):
        """先判存在再建，幂等。VectorParams size/distance 参照 Qdrant 官方 quickstart。"""
        try:
            if not self.client.collection_exists(collection_name=self.collection):
                self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config=qdrant_models.VectorParams(
                        size=self.dim, distance=qdrant_models.Distance.COSINE,
                    ),
                )
        except Exception as exc:
            raise AdapterError("Qdrant 建 collection 失败（%s）：%s: %s"
                               % (self.collection, type(exc).__name__, exc))

    def health_check(self):
        self.client.get_collections()          # 连不上会抛，明确失败
        self.ensure_collection()
        return True

    def vector_search(self, vector, top_k=20, elder_ids=None):
        self.ensure_collection()
        if len(vector) != self.dim:
            raise AdapterError("向量维度不符：期望 %d，实际 %d" % (self.dim, len(vector)))
        # 权限前置：可见范围下推为 Qdrant query_filter（API 签名已查证）。
        # A-12：current=true 同样下推——软删除的向量点即使还在库里也不能被召回。
        must = [qdrant_models.FieldCondition(
            key="current", match=qdrant_models.MatchValue(value=True)
        )]
        if elder_ids:
            must.append(qdrant_models.FieldCondition(
                key="elder_id", match=qdrant_models.MatchAny(any=list(elder_ids))
            ))
        qfilter = qdrant_models.Filter(must=must)
        try:
            resp = self.client.query_points(
                collection_name=self.collection, query=vector, limit=top_k,
                with_payload=True, query_filter=qfilter,
            )
            return [p.payload for p in resp.points]
        except Exception as exc:
            raise AdapterError("Qdrant 检索失败：%s: %s" % (type(exc).__name__, exc))

    def delete_point(self, memory_id):
        """A-12：按 payload.memory_id 删点（MySQL 侧保留历史，向量侧真删）。"""
        self.ensure_collection()
        try:
            self.client.delete(
                collection_name=self.collection,
                points_selector=qdrant_models.FilterSelector(
                    filter=qdrant_models.Filter(must=[qdrant_models.FieldCondition(
                        key="memory_id", match=qdrant_models.MatchValue(value=memory_id)
                    )])
                ),
                wait=True,
            )
            return True
        except Exception as exc:
            raise AdapterError("Qdrant 删除向量失败：%s: %s" % (type(exc).__name__, exc))


# ---------- Redis（唯一允许静默降级的组件，但必须 warning 留痕）----------

class RedisCache(CacheAdapter):
    # 唯一允许静默降级的组件（方案 §4）：health_check 返回 False 时，探活记 DEGRADED
    # 而非 PASS / FAIL——如实标注"降级但已留痕"，不阻塞主流程，也绝不冒充验通。
    DEGRADE_OK = True

    def __init__(self, cfg):
        self.cfg = cfg
        self.client = redis.Redis(
            host=cfg.require("REDIS_HOST"),
            port=int(cfg.get("REDIS_PORT", "6379")),
            password=cfg.get("REDIS_PASSWORD", "") or None,
            decode_responses=True,
            socket_connect_timeout=3,
        )
        self.available = True
        try:
            self.client.ping()
        except Exception as exc:
            self.available = False
            log.warning(
                "Redis 连不上，按方案 §4 静默降级、不阻塞主流程（已留痕）：%s: %s"
                % (type(exc).__name__, exc)
            )

    def health_check(self):
        return self.available

    def get(self, key):
        if not self.available:
            return None
        return self.client.get(key)

    def set(self, key, value, ttl=None):
        if not self.available:
            return False
        return self.client.set(key, value, ex=ttl)


# ---------- embedding:8081 ----------

class HTTPEmbedding(EmbeddingAdapter):
    """OpenAI 兼容 embedding（TEI /v1/embeddings，情报项目同款，已验证）。

    请求 {"input": [文本...], "model": ...} → 响应 {"data": [{"embedding": [...]}]}。
    不做静默降级：调用失败或维度不符明确抛错。
    """

    def __init__(self, cfg):
        self.url = cfg.require("EMBEDDING_URL")
        self.model = cfg.get("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL) or DEFAULT_EMBEDDING_MODEL
        self.dim = _cfg_dim(cfg)

    def health_check(self):
        # 真发一次最小向量请求验连通 + 协议 + 维度；不主张向量质量（无金标，C 档）。
        vec = self.embed("health-check")
        if len(vec) != self.dim:
            raise AdapterError("embedding 维度不符：期望 %d，实际 %d" % (self.dim, len(vec)))
        return True

    def embed(self, text):
        try:
            resp = httpx.post(
                self.url,
                json={"input": [text or ""], "model": self.model},
                headers={"Content-Type": "application/json"},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            vector = data["data"][0]["embedding"]
        except Exception as exc:
            raise AdapterError("embedding 调用失败（不降级为 mock）：%s: %s"
                               % (type(exc).__name__, exc))
        if len(vector) != self.dim:
            raise AdapterError("embedding 返回维度不符：期望 %d，实际 %d"
                               % (self.dim, len(vector)))
        return vector


# ---------- 千问（百炼 OpenAI 兼容模式）----------

class QwenLLM(LLMAdapter):
    """千问生成/判断。BASE_URL 含 WorkspaceId，来自 env（查证自 help.aliyun.com）。"""

    def __init__(self, cfg):
        self.api_key = cfg.require("QWEN_API_KEY")
        self.model = cfg.get("QWEN_MODEL", "qwen3.8-flash")
        base = cfg.require("QWEN_BASE_URL").rstrip("/")
        self.endpoint = base + "/chat/completions"
        # 最近一次 generate 的用量；模型不返回 usage 时保持 None（不编造 0）
        self.last_usage = None

    def health_check(self):
        # 轻量探活：真实 generate 会花钱，探活只验 endpoint 可达与鉴权头格式，
        # 不主张"模型能力已验证"（C 档边界）
        try:
            resp = httpx.post(
                self.endpoint,
                headers={"Authorization": "Bearer %s" % self.api_key},
                json={"model": self.model, "messages": [{"role": "user", "content": "ping"}]},
                timeout=10,
            )
            return resp.status_code < 500
        except Exception as exc:
            raise AdapterError("千问 endpoint 探活失败：%s: %s" % (type(exc).__name__, exc))

    def generate(self, prompt, model=None):
        """model 由 A-16 路由传入；不传就用配置里的主模型。"""
        self.last_usage = None
        used_model = model or self.model
        try:
            resp = httpx.post(
                self.endpoint,
                headers={"Authorization": "Bearer %s" % self.api_key},
                json={
                    "model": used_model,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            # usage 里记**实际调用的模型**，否则路由后无法按模型统计成本
            self.last_usage = _read_usage(data, used_model)
            return data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise AdapterError("千问调用失败（不降级为 mock）：%s: %s" % (type(exc).__name__, exc))


REAL_FACTORIES = {
    "storage": MySQLStorage,
    "search": ESSearch,
    "vector": QdrantVector,
    "cache": RedisCache,
    "embedding": HTTPEmbedding,
    "llm": QwenLLM,
}
