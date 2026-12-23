"""A-11 / A-12 / A-13：候选画像确认、记忆删除、记忆蒸馏。

三条共同点：都要能回答"这条记忆现在到底在不在检索里"，
所以断言都落在 `_recall`（检索池）与 storage 两侧，不只看接口返回。
"""

import unittest

import elder_agent.services.demo_service as api
from elder_agent.memory.candidate import candidate_to_memory, extract_candidates
from elder_agent.memory.distill import distill_day
from elder_agent.schema.models import Memory, Turn
from tests.fakes import CLAIM_OK

REVIEWER = api.REVIEWER_CLAIM
ELDER = "E001"


class CandidateExtractionTest(unittest.TestCase):
    def test_extracts_family_location(self):
        got = extract_candidates("我女儿在杭州市工作，挺忙的", "2026-12-02T10:00:00", ELDER)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].field, "家属所在地")
        self.assertEqual(got[0].content, "家属所在地：杭州市")
        self.assertIn(got[0].source_anchor, "我女儿在杭州市工作，挺忙的")

    def test_extracts_job_and_hobby(self):
        text = "我以前是中学老师，平时喜欢下象棋。"
        fields = {c.field for c in extract_candidates(text, "2026-12-02T10:00:00", ELDER)}
        self.assertEqual(fields, {"职业", "喜好"})

    def test_plain_chat_yields_nothing(self):
        self.assertEqual(extract_candidates("今天天气不错，吃了碗面", "2026-12-02T10:00:00", ELDER), [])

    def test_sensitive_text_never_becomes_candidate(self):
        text = "我女儿在杭州市，身份证号 110101199001011234"
        self.assertEqual(extract_candidates(text, "2026-12-02T10:00:00", ELDER), [])

    def test_anchor_is_verbatim(self):
        text = "我儿子在苏州市住"
        for cand in extract_candidates(text, "2026-12-02T10:00:00", ELDER):
            self.assertIn(cand.source_anchor, text)

    def test_colloquial_degree_words_are_extracted(self):
        """老人真实口语带程度副词（可/挺/就/最/特别），不能当成"没说过"。

        用户 2026-12-03 反馈："我可喜欢听京剧了"抽不出来。原规则只认
        「我+喜欢」紧邻，口语里几乎不这么说话——这是漏抽，不是精确。
        """
        cases = {
            "我可喜欢听京剧了": "听京剧",
            "我挺爱听戏的": "听戏",
            "我就爱听京剧": "听京剧",
            "我特别喜欢听相声": "听相声",
            "我最爱吃饺子": "吃饺子",
            "我可爱吃辣了": "吃辣",
        }
        for text, expect in cases.items():
            got = extract_candidates(text, "2026-12-03T10:00:00", ELDER)
            self.assertEqual([c.content for c in got], ["喜好：" + expect],
                             "口语没抽出或值不对：%s" % text)

    def test_hobby_value_keeps_verb_and_drops_particle(self):
        """值要含动词、不带句末语气词：'听京剧了' → '听京剧'。

        用零宽断言 `爱(?=吃|喝|听)` 才能做到——否则「爱吃辣」只剩一个"辣"。
        """
        got = extract_candidates("我可喜欢听京剧了", "2026-12-03T10:00:00", ELDER)
        self.assertEqual(got[0].content, "喜好：听京剧")
        self.assertNotIn("了", got[0].content)
        # 锚点仍是原文逐字片段，不受值清洗影响
        self.assertIn(got[0].source_anchor, "我可喜欢听京剧了")

    def test_loose_hobby_still_rejected(self):
        """放宽的是程度副词，不是"凡是喜欢都算"——这几条必须继续抽不出来。"""
        for text in ("喜欢下雨天", "我太喜欢了", "我爱京剧", "我讨厌吃青菜",
                     "我今天不太舒服"):
            self.assertEqual(
                extract_candidates(text, "2026-12-03T10:00:00", ELDER), [],
                "不该成为画像却被抽出来了：%s" % text)


class CandidateConfirmTest(unittest.TestCase):
    def _svc_with_candidate(self):
        svc = api.DemoService()
        svc.elder_send(CLAIM_OK, "我女儿在杭州市工作")
        items = svc.memory_candidates(REVIEWER, ELDER)["candidates"]
        self.assertEqual(len(items), 1)
        return svc, items[0]

    def test_pending_candidate_is_not_in_retrieval(self):
        svc, cand = self._svc_with_candidate()
        memory_id = "M-%s" % cand["candidate_id"]
        self.assertFalse(any(m.memory_id == memory_id for m in svc.memories))
        recalled = svc._recall("杭州市", 5, [ELDER], "all")
        self.assertFalse(any(r["memory_id"] == memory_id for r in recalled))

    def test_confirm_writes_profile_and_becomes_retrievable(self):
        svc, cand = self._svc_with_candidate()
        res = svc.memory_confirm(REVIEWER, cand["candidate_id"], True)
        self.assertEqual(res["candidate_status"], "confirmed")
        memory_id = res["memory_id"]

        profile = [m for m in svc.storage.list_memories(ELDER, layer="profile")
                   if m.memory_id == memory_id]
        self.assertEqual(len(profile), 1)
        self.assertTrue(profile[0].current)
        self.assertEqual(profile[0].field, "家属所在地")

        recalled = svc._recall("杭州市", 5, [ELDER], "all")
        self.assertTrue(any(r["memory_id"] == memory_id for r in recalled))

    def test_reconfirm_does_not_duplicate(self):
        svc, cand = self._svc_with_candidate()
        svc.memory_confirm(REVIEWER, cand["candidate_id"], True)
        again = svc.memory_confirm(REVIEWER, cand["candidate_id"], True)
        self.assertEqual(again["candidate_status"], "confirmed")
        self.assertEqual(again["memory_id"], "")
        self.assertEqual(len([m for m in svc.memories
                              if m.memory_id == "M-%s" % cand["candidate_id"]]), 1)

    def test_reject_never_writes_memory(self):
        svc, cand = self._svc_with_candidate()
        res = svc.memory_confirm(REVIEWER, cand["candidate_id"], False)
        self.assertEqual(res["candidate_status"], "rejected")
        self.assertFalse(any(m.memory_id == "M-%s" % cand["candidate_id"]
                             for m in svc.memories))

    def test_missing_candidate_raises(self):
        svc = api.DemoService()
        with self.assertRaises(KeyError):
            svc.memory_confirm(REVIEWER, "C-不存在", True)


class MemoryDeleteTest(unittest.TestCase):
    def _confirmed_memory(self):
        svc = api.DemoService()
        svc.elder_send(CLAIM_OK, "我女儿在杭州市工作")
        cand = svc.memory_candidates(REVIEWER, ELDER)["candidates"][0]
        return svc, svc.memory_confirm(REVIEWER, cand["candidate_id"], True)["memory_id"]

    def test_delete_stops_recall_but_keeps_history(self):
        svc, memory_id = self._confirmed_memory()
        self.assertTrue(any(r["memory_id"] == memory_id
                            for r in svc._recall("杭州市", 5, [ELDER], "all")))

        res = svc.memory_delete(REVIEWER, memory_id, reason="老人说记错了")
        self.assertTrue(res["closed"])
        self.assertTrue(res["vector_deleted"])
        self.assertFalse(res["degraded"])

        # 召回不到
        self.assertFalse(any(r["memory_id"] == memory_id
                             for r in svc._recall("杭州市", 5, [ELDER], "all")))
        # 但历史还在（可审计），只是关窗
        rows = [m for m in svc.storage.list_memories(ELDER) if m.memory_id == memory_id]
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].current)
        self.assertTrue(rows[0].valid_to)
        # 向量库确实被要求删除（不是只在 MySQL 关窗）
        self.assertIn(memory_id, svc.vector.deleted)

    def test_vector_failure_is_reported_not_swallowed(self):
        svc, memory_id = self._confirmed_memory()

        class BrokenVector:
            def vector_search(self, vector, top_k=20, elder_ids=None):
                return []

            def delete_point(self, mid):
                raise RuntimeError("qdrant 挂了")

        svc.vector = BrokenVector()
        res = svc.memory_delete(REVIEWER, memory_id)
        self.assertFalse(res["vector_deleted"])
        self.assertIn("qdrant 挂了", res["degraded"])

    def test_missing_memory_raises(self):
        svc = api.DemoService()
        with self.assertRaises(KeyError):
            svc.memory_delete(REVIEWER, "M-不存在")


class DistillTest(unittest.TestCase):
    def test_distill_uses_only_verbatim_elder_sentences(self):
        turns = [
            Turn(elder_id=ELDER, role="elder", text="昨天女儿带我去公园了",
                 created_at="2026-12-02T09:00:00"),
            Turn(elder_id=ELDER, role="agent", text="那挺好的呀",
                 created_at="2026-12-02T09:00:01"),
            Turn(elder_id=ELDER, role="elder", text="晒了会儿太阳，心里挺高兴",
                 created_at="2026-12-02T09:02:00"),
        ]
        memory = distill_day(ELDER, "2026-12-02", turns)
        self.assertIsNotNone(memory)
        self.assertEqual(memory.layer, "episodic")
        self.assertEqual(memory.memory_id, "M-EP-%s-2026-12-02" % ELDER)
        # 每句都能在 turn 原文里逐字找到，且 Agent 的话没被拼进来
        parts = memory.content.split("；")
        sources = [t.text for t in turns if t.role == "elder"]
        self.assertEqual(parts, sources)
        self.assertNotIn("那挺好的呀", memory.content)
        self.assertEqual(memory.source_anchor, sources[0])

    def test_no_turns_means_no_memory(self):
        self.assertIsNone(distill_day(ELDER, "2026-12-02", []))

    def test_agent_only_turns_do_not_produce_memory(self):
        turns = [Turn(elder_id=ELDER, role="agent", text="嗯，我记着呢",
                      created_at="2026-12-02T09:00:00")]
        self.assertIsNone(distill_day(ELDER, "2026-12-02", turns))

    def test_service_distill_is_idempotent(self):
        svc = api.DemoService()
        svc.elder_send(CLAIM_OK, "昨天女儿带我去公园了，心里挺高兴的。")
        first = svc.memory_distill(REVIEWER, ELDER)
        self.assertTrue(first["distilled"])
        again = svc.memory_distill(REVIEWER, ELDER)
        self.assertFalse(again["distilled"])
        self.assertEqual(again["reason"], "already_distilled")
        episodic = [m for m in svc.storage.list_memories(ELDER, layer="episodic")]
        self.assertEqual(len(episodic), 1)

    def test_distilled_content_traces_back_to_turn_table(self):
        svc = api.DemoService()
        svc.elder_send(CLAIM_OK, "昨天女儿带我去公园了，心里挺高兴的。")
        res = svc.memory_distill(REVIEWER, ELDER)
        stored = " ".join(t.text for t in svc.storage.list_turns(ELDER))
        for sentence in res["content"].split("；"):
            self.assertIn(sentence, stored)

    def test_draft_triggers_distillation(self):
        svc = api.DemoService()
        svc.elder_send(CLAIM_OK, "昨天女儿带我去公园了，心里挺高兴的。")
        res = svc.reviewer_draft(REVIEWER, ELDER)
        self.assertTrue(res["distilled"])
        self.assertTrue(res["distilled"][0].startswith("M-EP-%s-" % ELDER))

    def test_distill_reports_empty_day_honestly(self):
        svc = api.DemoService()
        res = svc.memory_distill(REVIEWER, ELDER, "2020-01-01")
        self.assertFalse(res["distilled"])
        self.assertEqual(res["reason"], "no_elder_turns")


class CandidateToMemoryTest(unittest.TestCase):
    def test_memory_id_is_derived_from_candidate(self):
        cand = extract_candidates("我女儿在杭州市工作", "2026-12-02T10:00:00", ELDER)[0]
        memory = candidate_to_memory(cand)
        self.assertIsInstance(memory, Memory)
        self.assertEqual(memory.memory_id, "M-%s" % cand.candidate_id)
        self.assertEqual(memory.source_anchor, cand.source_anchor)


if __name__ == "__main__":
    unittest.main()
