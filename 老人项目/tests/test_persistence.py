"""A-01 / A-02 验收：对话与信号落库、重启可见、库空才用演示数据。

只断言**代码能判定**的事实（写了没写、读回没读回、id 唯不唯一、失败有没有留痕），
不主张对话质量，也不主张召回效果。

用注入同一个 MockStorage 模拟"服务重启后接同一份库"，不伪造真实连接；
真 MySQL 的端到端验证需要服务器可用，另行跑（本文件不冒充已连真库）。
"""

import unittest
import warnings

import elder_agent.adapters.adapters as adapters
import elder_agent.services.demo_service as api
from elder_agent.core.config import Config

ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}
REVIEWER = {"elder_id": "R001", "role": "reviewer", "checkin_status": "在住"}


class _BrokenStorage(adapters.MockStorage):
    """模拟库不可达：启动读库直接失败。"""

    def list_elders(self):
        raise adapters.AdapterError("模拟连接超时：示例数据库")


class _NoTurnWriteStorage(adapters.MockStorage):
    """模拟写失败：对话仍在内存里跑完，但落库抛错。"""

    def save_turns(self, turns):
        raise RuntimeError("模拟写 turn 失败")


class TestTurnPersistence(unittest.TestCase):
    def test_one_round_writes_elder_and_agent_turns(self):
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        svc.elder_send(ELDER, "昨天女儿带我去公园了，心里挺高兴的。")

        turns = storage.list_turns("E001")
        self.assertEqual([t.role for t in turns], ["elder", "agent"])
        self.assertEqual(turns[0].text, "昨天女儿带我去公园了，心里挺高兴的。")
        # 同一轮的两条 turn 共享 session_id，回放才能按会话取回
        self.assertEqual(turns[0].session_id, turns[1].session_id)
        self.assertTrue(turns[0].session_id.startswith("sess-E001-"))

    def test_turns_keep_chronological_order(self):
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        svc.elder_send(ELDER, "第一句：心里挺高兴的。")
        svc.elder_send(ELDER, "第二句：想去公园走走。")

        elder_texts = [t.text for t in storage.list_turns("E001") if t.role == "elder"]
        self.assertEqual(elder_texts, ["第一句：心里挺高兴的。", "第二句：想去公园走走。"])

    def test_list_turns_limit_returns_latest(self):
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        svc.elder_send(ELDER, "第一句")
        svc.elder_send(ELDER, "第二句")

        latest = storage.list_turns("E001", limit=2)
        self.assertEqual([t.role for t in latest], ["elder", "agent"])
        self.assertEqual(latest[0].text, "第二句")

    def test_danger_message_without_reply_still_records_elder_turn(self):
        # 危机话术命中时 reply 为空，但老人说的这句话必须留档（事后核查的唯一依据）
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        res = svc.elder_send(ELDER, "活着没什么意思")

        self.assertEqual(res["status"], "escalated")
        turns = storage.list_turns("E001")
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0].role, "elder")


class TestRestartSeesData(unittest.TestCase):
    def test_restart_loads_turns_and_signals(self):
        storage = adapters.MockStorage()
        first = api.DemoService(storage=storage)
        first.elder_send(ELDER, "昨天女儿带我去公园了，心里挺高兴的。")

        again = api.DemoService(storage=storage)
        self.assertEqual(again.data_source, "storage")
        texts = [m["text"] for m in again.messages["E001"]]
        self.assertIn("昨天女儿带我去公园了，心里挺高兴的。", texts)
        self.assertTrue(again.signals["E001"])
        self.assertTrue(again.turn_counts["E001"] >= 1)

    def test_restart_does_not_mix_seed_demo_content(self):
        storage = adapters.MockStorage()
        api.DemoService(storage=storage).elder_send(ELDER, "今天挺高兴的")

        again = api.DemoService(storage=storage)
        joined = " ".join(m["text"] for m in again.messages["E001"])
        self.assertNotIn("历史演示数据", joined)   # 有真数据就不该再掺演示内容
        # 证据池也不能掺 seed 原文，否则日报会把演示句子当成这次对话的出处
        pool = again._utterance_map("E001")["E001"]
        self.assertNotIn("你问我老伴啊，他走了好几年了。", pool)

    def test_confirm_state_survives_restart(self):
        storage = adapters.MockStorage()
        first = api.DemoService(storage=storage)
        res = first.elder_send(ELDER, "心里挺高兴的，翻来覆去，话到嘴边")
        sid = res["signals"][0]["signal_id"]
        first.reviewer_confirm_signal(REVIEWER, sid, True)

        again = api.DemoService(storage=storage)
        stored = [s for s in again.signals["E001"] if s.signal_id == sid][0]
        self.assertTrue(stored.confirmed)


class TestSignalIds(unittest.TestCase):
    def test_multiple_signals_in_one_sentence_get_distinct_ids(self):
        # 原实现给整批同一 id，落库时后一条覆盖前一条，核查人只看得到一条
        storage = adapters.MockStorage()
        svc = api.DemoService(storage=storage)
        res = svc.elder_send(ELDER, "心里挺高兴的，翻来覆去，话到嘴边")

        ids = [s["signal_id"] for s in res["signals"]]
        self.assertGreater(len(ids), 1, "这句话应命中多个信号，否则测不到本 bug")
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len({s.signal_id for s in storage.signals}), len(ids))

    def test_signal_id_unique_across_service_restarts(self):
        # 进程重启后内部序号归零，id 必须仍不复用（否则主键冲突静默丢行）
        storage = adapters.MockStorage()
        api.DemoService(storage=storage).elder_send(ELDER, "心里挺高兴的")
        api.DemoService(storage=storage).elder_send(ELDER, "心里挺高兴的")

        ids = [s.signal_id for s in storage.signals]
        self.assertEqual(len(ids), len(set(ids)))


class TestFallback(unittest.TestCase):
    def test_empty_storage_falls_back_to_seed(self):
        svc = api.DemoService(storage=adapters.MockStorage())
        self.assertEqual(svc.data_source, "seed")
        self.assertEqual(svc.hydrate_error, "")
        self.assertTrue(svc.messages["E001"])       # 演示历史，保证页面不空白

    def test_storage_failure_falls_back_with_reason(self):
        svc = api.DemoService(storage=_BrokenStorage())
        self.assertEqual(svc.data_source, "seed")
        self.assertIn("模拟连接超时", svc.hydrate_error)
        # 退回演示数据后服务仍可用，不能因为读库失败整个挂掉
        self.assertTrue(svc.messages["E001"])

    def test_real_banner_reports_read_failure_not_success(self):
        svc = api.DemoService(storage=_BrokenStorage())
        # 只改配置对象验证横幅文案，不重跑适配器构造（真连需要服务器）
        svc.cfg = Config({"MYSQL_HOST": "127.0.0.1"})
        banner = svc.banner()
        self.assertIn("读库失败", banner)
        self.assertIn("不是真实记录", banner)

    def test_write_failure_does_not_break_conversation(self):
        svc = api.DemoService(storage=_NoTurnWriteStorage())
        with self.assertLogs("elder_agent.service", level="WARNING") as caught:
            res = svc.elder_send(ELDER, "今天挺高兴的")
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["reply"])
        self.assertTrue(any("落库失败" in m for m in caught.output))


if __name__ == "__main__":
    unittest.main()
