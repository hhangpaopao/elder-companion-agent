"""D19 三页面视图 + 破坏性测试（方案 §2.1 / §6B / 上个项目并发教训）。

覆盖：三视图权限边界、摘要导航 vs 原文真相源、查不到=生成中、
坏输入不崩、并发不串台（多 session 同时跑，event/记忆不混）。
"""

import threading
import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.security.identity import TokenError
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.schema.models import Signal
from elder_agent.processor.report.report import PeriodicReport
from elder_agent.processor.report.views import elder_chat_view, family_report_view, reviewer_dashboard_view

ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
FAMILY = {"elder_id": "E001", "role": "family", "checkin_status": "在住"}
REVIEWER = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}


class CountingLLM:
    def __init__(self):
        self.calls = 0

    def generate(self, prompt, model=None):
        self.calls += 1
        return "回复:" + str(prompt)[:10]


class TestViews(unittest.TestCase):
    def test_elder_view_isolated(self):
        msgs = [{"elder_id": "E001", "text": "我的"}, {"elder_id": "E002", "text": "别人的"}]
        v = elder_chat_view(ELDER, "E001", msgs)
        self.assertEqual(v.status, "ok")
        self.assertEqual(len(v.data["messages"]), 1)

    def test_elder_view_checked_out_rejected(self):
        v = elder_chat_view(dict(ELDER, checkin_status="退住"), "E001", [])
        self.assertEqual(v.status, "rejected")

    def test_elder_view_cross_access_rejected(self):
        v = elder_chat_view(ELDER, "E002", [])
        self.assertEqual(v.status, "rejected")

    def test_family_only_published_no_anchor(self):
        pub = PeriodicReport("R1", "E001", "p", status="published",
                             layers={"事实层": [{"content": "想老伴", "anchor": "他走了"}],
                                     "观察层": ["观察"], "候选层": [], "声明层": ["D"]})
        draft = PeriodicReport("R2", "E001", "p", status="draft", layers={})
        v = family_report_view(FAMILY, "E001", [pub, draft])
        self.assertEqual(len(v.data["reports"]), 1)
        self.assertNotIn("anchor", str(v.data["reports"][0]["事实层"]))

    def test_family_wrong_role_rejected(self):
        with self.assertRaises(TokenError):
            family_report_view(ELDER, "E001", [])

    def test_family_no_report_is_generating(self):
        v = family_report_view(FAMILY, "E001", [])
        self.assertEqual(v.status, "generating")
        self.assertIn("不是无数据", v.reason)

    def test_reviewer_sees_anchor_and_origin(self):
        sig = Signal("S1", "E001", "孤独想念", "想老伴", "他走了好几年", "t")
        v = reviewer_dashboard_view(REVIEWER, "E001", daily={"date": "d"},
                                    signals=[sig], summary="今天提到老伴")
        self.assertEqual(v.status, "ok")
        self.assertEqual(v.data["today_signals"][0]["anchor"], "他走了好几年")
        self.assertIn("原文是真相源", v.data["summary"])
        self.assertEqual(v.data["today_signals"][0]["origin"], "想老伴")

    def test_review_signal_carries_confirmed_state(self):
        sig_done = Signal("S1", "E001", "心情倾向", "挺高兴", "心里挺高兴", "t")
        sig_done.confirmed = True
        sig_pending = Signal("S2", "E001", "孤独想念", "想老伴", "他走了好几年", "t")
        v = reviewer_dashboard_view(REVIEWER, "E001", daily={"date": "d"},
                                    signals=[sig_done, sig_pending], summary="")
        self.assertEqual(v.status, "ok")
        states = {s["signal_id"]: s["confirmed"] for s in v.data["today_signals"]}
        self.assertEqual(states, {"S1": True, "S2": False})

    def test_reviewer_no_data_is_generating(self):
        v = reviewer_dashboard_view(REVIEWER, "E001")
        self.assertEqual(v.status, "generating")
        self.assertIn("不是无数据", v.reason)

    def test_bad_input_does_not_crash(self):
        # 坏输入：None claim、缺字段——明确拒绝，不 500
        with self.assertRaises(ValueError):
            elder_chat_view({}, "E001", [])
        v = elder_chat_view(ELDER, "E001", None)
        self.assertEqual(v.status, "ok")            # messages None 当空处理，不崩
        self.assertEqual(v.data["messages"], [])


class TestConcurrency(unittest.TestCase):
    def test_parallel_sessions_no_cross_talk(self):
        # 8 个线程各跑一个 session，验证 event 与记忆不串台（上个项目并发教训）
        storage = adapters.MockStorage()
        errors = []

        def worker(i):
            try:
                lp = ConversationLoop(storage=storage, llm=CountingLLM())
                lp.run(ELDER, "你好%d" % i, "conc-%d" % i)
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        for i in range(8):
            evs = storage.list_events("conc-%d" % i)
            self.assertEqual(len(evs), 8)                       # 每 session 各 8 event
            self.assertTrue(all(e.session_id == "conc-%d" % i for e in evs))  # 不跨 session

    def test_shared_storage_thread_safety_of_call_ids(self):
        # call_id 生成器在并发下不重复（全局计数器 + GIL 下的 +=1 需验证）
        from elder_agent.security.events import new_call_id
        ids = []
        lock = threading.Lock()

        def gen():
            for _ in range(200):
                cid = new_call_id("c")
                with lock:
                    ids.append(cid)

        threads = [threading.Thread(target=gen) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(len(ids), 1000)
        self.assertEqual(len(set(ids)), 1000)        # 无重复 call_id


if __name__ == "__main__":
    unittest.main()
