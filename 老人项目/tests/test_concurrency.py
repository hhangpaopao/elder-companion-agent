"""A-04 验收：并发隔离。

ThreadingHTTPServer 是多线程，而 Loop 原先把事件池挂在实例上、每轮开头 clear：
两个请求并发时，后到的 clear 会把先到的事件清掉，落库的 event 缺行、配对核查失败。
现在每轮新建 sink、同一老人串行。这里用线程池真并发地打，断言不串台。
"""

import threading
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import elder_agent.services.demo_service as api
from elder_agent.security.events import pairing_ok

ELDER_A = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
ELDER_B = {"elder_id": "E002", "role": "elder", "checkin_status": "在住"}


def _events_by_session(storage):
    grouped = {}
    for ev in storage.events:
        grouped.setdefault(ev.session_id, []).append(ev)
    return grouped


class TestConcurrentIsolation(unittest.TestCase):
    def test_two_elders_twenty_rounds_no_mixing(self):
        svc = api.DemoService()
        texts = {"E001": "E001 说的第%d句话", "E002": "E002 说的第%d句话"}

        def send(eid, i):
            claim = ELDER_A if eid == "E001" else ELDER_B
            return svc.elder_send(claim, texts[eid] % i)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(send, eid, i) for eid in ("E001", "E002")
                       for i in range(10)]
            results = [f.result() for f in futures]

        self.assertTrue(all(r["status"] == "ok" for r in results))

        # 1) 消息不串：E001 的消息里不能出现 E002 的原话
        for mine, other in (("E001", "E002"), ("E002", "E001")):
            joined = " ".join(m["text"] for m in svc.messages[mine])
            self.assertNotIn(other, joined)
        self.assertEqual(svc.turn_counts["E001"], 10)
        self.assertEqual(svc.turn_counts["E002"], 10)

        # 2) 事件不串：每轮独立 session，条数一致、配对全部成立
        grouped = _events_by_session(svc.storage)
        self.assertEqual(len(grouped), 20, "20 轮应有 20 个独立 session")
        for sid, events in grouped.items():
            ok, bad_call, counts = pairing_ok(events)
            self.assertTrue(ok, "session %s 配对失败：%s %s" % (sid, bad_call, counts))
            # 闲聊不触发检索：gate/danger_gate/generate/done 四步 = 8 条
            kinds = Counter(ev.kind for ev in events)
            self.assertEqual(kinds["start"], 4, sid)
            self.assertEqual(kinds["end"], 4, sid)
            self.assertEqual(len({ev.session_id for ev in events}), 1)

        # 3) 事件不重复 id（seq 与 event_id 都要唯一）
        event_ids = [ev.event_id for ev in svc.storage.events]
        self.assertEqual(len(event_ids), len(set(event_ids)))
        seqs = [ev.seq for ev in svc.storage.events]
        self.assertEqual(len(seqs), len(set(seqs)), "seq 并发分配不能重复")

    def test_same_elder_concurrent_rounds_not_lost(self):
        svc = api.DemoService()

        def send(i):
            return svc.elder_send(ELDER_A, "同一老人的第%d句" % i)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(send, range(20)))

        self.assertTrue(all(r["status"] == "ok" for r in results))
        # 计数不丢是串行锁的直接证据：原实现并发下 += 会丢更新
        self.assertEqual(svc.turn_counts["E001"], 20)
        elder_msgs = [m for m in svc.messages["E001"] if m["role"] == "elder"]
        self.assertEqual(len(elder_msgs), 22)          # seed 2 + 新发 20

    def test_each_round_has_its_own_sink(self):
        svc = api.DemoService()
        self.assertIsNotNone(svc.loop.sink_factory,
                             "没接 factory 就等于没做并发隔离")
        first = svc.loop.sink_factory()
        second = svc.loop.sink_factory()
        self.assertIsNot(first, second)
        self.assertIsNot(first.events, second.events)


class TestSinkFactoryDoesNotBreakSequential(unittest.TestCase):
    def test_factory_path_still_persists_events(self):
        svc = api.DemoService()
        res = svc.elder_send(ELDER_A, "我今天挺高兴的")
        self.assertEqual(res["status"], "ok")
        sid = svc.storage.events[0].session_id
        self.assertEqual(len(svc.storage.list_events(sid)), 8, "一轮应有 8 条 start/end")


if __name__ == "__main__":
    unittest.main()
