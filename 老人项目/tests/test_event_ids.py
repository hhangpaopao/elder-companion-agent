"""A-03 验收：event_id 跨进程唯一 + 事件物理顺序有据 + 冲突不再静默。

原来 `new_call_id` 只有进程内自增序号，服务重启归零；`event_id` 是主键、写入用
`INSERT IGNORE`，于是重启后新会话的 start 事件会被**悄悄丢掉**（审计缺行、回放报缺 start）。
这里用"替换进程前缀 + 重置序号"模拟两个进程，断言 id 不再相交。
"""

import unittest
import warnings

import elder_agent.adapters.adapters as adapters
import elder_agent.security.events as events_mod
from elder_agent.adapters.real_adapters import MySQLStorage
from elder_agent.core.config import Config
from elder_agent.schema.models import Event
from elder_agent.security.events import EventSink, emit_pair


class _FakeCursor:
    """第 2 次写入返回 rowcount=0，模拟主键冲突被 INSERT IGNORE 跳过。"""

    def __init__(self):
        self.rowcount = 0
        self.calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, args=None):
        self.calls += 1
        self.rowcount = 0 if self.calls == 2 else 1


class _FakeConn:
    def __init__(self, cur):
        self._cur = cur

    def cursor(self):
        return self._cur


class TestCallIdUniqueness(unittest.TestCase):
    def setUp(self):
        self._old_tag = events_mod._PROC_TAG
        self._old_seq = events_mod.new_call_id._seq

    def tearDown(self):
        events_mod._PROC_TAG = self._old_tag
        events_mod.new_call_id._seq = self._old_seq

    def test_call_id_has_process_tag_and_sequence(self):
        cid = events_mod.new_call_id("retrieve")
        step, tag, seq = cid.split("-")
        self.assertEqual(step, "retrieve")
        self.assertEqual(len(tag), 6, "进程前缀应为 6 位十六进制")
        self.assertEqual(len(seq), 6)
        self.assertNotEqual(events_mod.new_call_id("retrieve"), cid)

    def test_two_processes_starting_from_zero_never_collide(self):
        # 进程 A：前缀 aaaaaa，序号从 0 开始
        events_mod._PROC_TAG = "aaaaaa"
        events_mod.new_call_id._seq = 0
        cids_a = [events_mod.new_call_id("gate") for _ in range(3)]
        # 进程 B：重启后前缀变了、序号也从 0 开始（这正是原来撞主键的场景）
        events_mod._PROC_TAG = "bbbbbb"
        events_mod.new_call_id._seq = 0
        cids_b = [events_mod.new_call_id("gate") for _ in range(3)]

        self.assertEqual(cids_a[0], "gate-aaaaaa-000001")
        self.assertEqual(cids_b[0], "gate-bbbbbb-000001")
        self.assertFalse(set(cids_a) & set(cids_b))

        eids_a = {"%s-start" % c for c in cids_a}
        eids_b = {"%s-start" % c for c in cids_b}
        self.assertFalse(eids_a & eids_b, "重启后 event_id 相交就会丢审计行")

    def test_event_id_fits_column_length(self):
        # 最长步骤名 guard.prepare(13) + 前缀 6 + 序号 6 + "-start"(6) = 32 < 64
        cid = events_mod.new_call_id("guard.prepare")
        self.assertLess(len("%s-start" % cid), 64)
        self.assertLess(len("AL-%s" % cid), 64)      # 危险预警 id 由 call_id 派生


class TestDuplicateIsReported(unittest.TestCase):
    def test_skipped_event_raises_warning_instead_of_silence(self):
        storage = MySQLStorage(Config({}))
        storage._connect = lambda: _FakeConn(_FakeCursor())   # 不连真库
        events = [
            Event(event_id="e1", tool_call_id="c1", session_id="s", elder_id="E001",
                  kind="start", detail="x"),
            Event(event_id="e2", tool_call_id="c1", session_id="s", elder_id="E001",
                  kind="end", detail="x"),
        ]
        with self.assertLogs("elder_agent.adapters", level="WARNING") as caught:
            storage.save_events(events)
        self.assertTrue(any("主键冲突被跳过" in m for m in caught.output),
                        "被丢弃的事件必须留痕，不能静默")


class TestEventOrder(unittest.TestCase):
    def test_mock_storage_assigns_increasing_seq(self):
        storage = adapters.MockStorage()
        sink = EventSink()
        for _ in range(2):
            with emit_pair(sink, events_mod.new_call_id("step"), "s-ord", "E001", "tool.x"):
                pass
        storage.save_events(sink.events)

        events = storage.list_events("s-ord")
        seqs = [ev.seq for ev in events]
        self.assertEqual(seqs, sorted(seqs), "seq 必须单调递增")
        self.assertEqual(len(set(seqs)), len(seqs), "seq 不能重复")
        self.assertEqual(seqs[0], 1)


if __name__ == "__main__":
    unittest.main()
