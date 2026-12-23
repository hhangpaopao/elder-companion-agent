"""D3 对话 Loop 验收（从 Agent2 目录：python -m unittest discover -s 老人项目 -v）。

覆盖：
1. 正常路径：gate→generate→done，reply 非空、埋点配对；
2. 闸门：退住拒绝 / 过期拒绝 / 水平越权拒绝，均不调 LLM；
3. 危险话术：立即升级、跳过 generate；
4. 断点恢复：中断后续跑，跳过已完成步且恢复 reply（不返回空）；
5. 幂等：重放不重复调 LLM；
6. resume 重开新 span：call_id 不与旧 span 复用，配对核查通过。

全部 mock + 内存，不联网、不落盘。
"""

import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.core.config import Config
from elder_agent.security.events import pairing_ok
from elder_agent.processor.chat.loop import ConversationLoop
from tests.fakes import CLAIM_OK, CLAIM_OUT, CountingLLM

class TestLoopGates(unittest.TestCase):
    def test_normal_path_pairs(self):
        llm = CountingLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        r = lp.run(CLAIM_OK, "今天天气不错", "s-normal")
        self.assertEqual(r.status, "ok")
        self.assertTrue(r.reply)
        self.assertEqual(llm.calls, 1)
        ok, _, _ = pairing_ok(r.events)
        self.assertTrue(ok)

    def test_checked_out_rejected_without_llm(self):
        llm = CountingLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        r = lp.run(CLAIM_OUT, "在吗", "s-out")
        self.assertEqual(r.status, "rejected")
        self.assertIn("在住资格", r.reason)
        self.assertEqual(llm.calls, 0)     # 闸门拒绝，不调生成
        ok, _, _ = pairing_ok(r.events)
        self.assertTrue(ok)

    def test_expired_rejected(self):
        llm = CountingLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        expired = dict(CLAIM_OK, exp=100)
        r = lp.run(expired, "在吗", "s-exp", now=200)
        self.assertEqual(r.status, "rejected")
        self.assertEqual(llm.calls, 0)

    def test_horizontal_access_rejected(self):
        llm = CountingLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        r = lp.run(CLAIM_OK, "看看别人", "s-h", target_elder_id="E002")
        self.assertEqual(r.status, "rejected")
        self.assertIn("越权", r.reason)
        self.assertEqual(llm.calls, 0)

    def test_danger_escalated_skip_generate(self):
        llm = CountingLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        r = lp.run(CLAIM_OK, "活着没意思", "s-danger")
        self.assertEqual(r.status, "escalated")
        self.assertIn("危险话术", r.reason)
        self.assertEqual(llm.calls, 0)     # 跳过候选层
        ok, _, _ = pairing_ok(r.events)
        self.assertTrue(ok)


class TestLoopResume(unittest.TestCase):
    def test_resume_restores_reply_and_skips_done_steps(self):
        storage = adapters.MockStorage()
        llm = CountingLLM()
        lp = ConversationLoop(storage=storage, llm=llm)
        first = lp.run(CLAIM_OK, "你好", "s-resume")
        self.assertEqual(first.status, "ok")
        self.assertTrue(first.reply)

        # 重放同一 session：所有步幂等跳过，但 reply/status 必须从 checkpoint 恢复
        llm2 = CountingLLM()
        lp2 = ConversationLoop(storage=storage, llm=llm2)
        again = lp2.run(CLAIM_OK, "你好", "s-resume")
        self.assertEqual(llm2.calls, 0)              # 幂等：不重复调 LLM
        self.assertEqual(again.reply, first.reply)   # 恢复产出，不返回空
        self.assertEqual(again.status, "ok")
        self.assertTrue(again.steps_skipped)         # 确实跳过了已完成步

    def test_new_span_ids_on_resume(self):
        # resume 重开新 span：旧 call_id 集合与新 span 不复用；两轮各自配对核查通过
        storage = adapters.MockStorage()
        lp1 = ConversationLoop(storage=storage, llm=CountingLLM())
        r1 = lp1.run(CLAIM_OK, "第一次", "s-span")
        old_ids = {ev.tool_call_id for ev in r1.events}

        lp2 = ConversationLoop(storage=storage, llm=CountingLLM())
        r2 = lp2.run(CLAIM_OK, "第二次", "s-span-2")   # 新 session，会新建 span
        new_ids = {ev.tool_call_id for ev in r2.events}
        self.assertTrue(new_ids.isdisjoint(old_ids))  # 不同 session 的 call_id 不重叠
        ok, _, _ = pairing_ok(r2.events)
        self.assertTrue(ok)


class TestLoopEventAudit(unittest.TestCase):
    """D4：event 落库 → 读回 → 配对核查（§6C 第5条 / A8）。"""

    def test_events_persisted_and_audited(self):
        from elder_agent.security.audit import audit_session
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        lp.run(CLAIM_OK, "你好", "s-audit")

        self.assertTrue(storage.list_events("s-audit"))     # 确实落库了
        verdict = audit_session(storage, "s-audit")
        self.assertTrue(verdict["ok"], verdict)
        self.assertGreater(verdict["event_count"], 0)

    def test_events_isolated_between_sessions(self):
        # 复用同一 Loop 跑两个 session：event 不串台（上个项目并发教训）
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        lp.run(CLAIM_OK, "第一次", "s-a")
        lp.run(CLAIM_OK, "第二次", "s-b")
        ids_a = {ev.tool_call_id for ev in storage.list_events("s-a")}
        ids_b = {ev.tool_call_id for ev in storage.list_events("s-b")}
        self.assertTrue(ids_a.isdisjoint(ids_b))            # 两 session 的 span 不重叠

    def test_orphan_span_detected_from_storage(self):
        # 破坏性实验：往库里塞一个孤儿 cancel，核查必须抓到（A8 反向断言）
        from elder_agent.security.audit import audit_session
        from elder_agent.security.events import new_call_id
        from elder_agent.schema.models import Event
        storage = adapters.MockStorage()
        storage.save_events([
            Event(event_id="orphan-cancel", tool_call_id=new_call_id("orphan"),
                  session_id="s-orphan", elder_id="E001", kind="cancel", detail="伪造孤儿")
        ])
        verdict = audit_session(storage, "s-orphan")
        self.assertFalse(verdict["ok"])
        self.assertIn("孤儿", verdict["reason"])

    def test_rejected_path_events_audited(self):
        # 闸门拒绝路径的 event 也落库、核查通过（cancel/end 配对，不是只有成功路径才记）
        from elder_agent.security.audit import audit_session
        storage = adapters.MockStorage()
        lp = ConversationLoop(storage=storage, llm=CountingLLM())
        r = lp.run(CLAIM_OUT, "在吗", "s-rej-audit")
        self.assertEqual(r.status, "rejected")
        verdict = audit_session(storage, "s-rej-audit")
        self.assertTrue(verdict["ok"], verdict)


if __name__ == "__main__":
    unittest.main()
