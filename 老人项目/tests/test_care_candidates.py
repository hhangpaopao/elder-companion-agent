"""护理任务候选（信号 → 任务）的断言测试。

测的是「哪类信号该建任务、哪类不该」这条规则，不主张"任务建得对老人有帮助"——
后者没有金标，不在本文件范围。
"""

import unittest

from elder_agent.care.candidates import build_candidates
from elder_agent.schema.models import Signal
from elder_agent.services.demo_service import DemoService

DAY = "2026-12-14"
REVIEWER = {"elder_id": "R001", "role": "reviewer", "checkin_status": "在住"}
FAMILY = {"elder_id": "F001", "role": "family", "checkin_status": "在住"}


def sig(stype, content, anchor, time_iso=None, sid=None, elder="E001"):
    return Signal(
        signal_id=sid or "SIG-%s-%s" % (stype, anchor),
        elder_id=elder,
        signal_type=stype,
        content=content,
        source_anchor=anchor,
        source_time=time_iso or (DAY + "T09:00:00"),
    )


class BuildCandidatesTest(unittest.TestCase):

    def test_positive_mood_creates_nothing(self):
        """正向情绪不建任务：陪伴不是每句好话都要跟进。"""
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏正向的词语", "挺高兴的"),
        ], DAY)
        self.assertEqual(out, [])

    def test_single_negative_is_low(self):
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏负向的词语", "睡不着"),
        ], DAY)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "comfort")
        self.assertEqual(out[0]["severity"], "low")   # 单条是常态，不夸大
        self.assertTrue(out[0]["create_task"])

    def test_two_negatives_raise_medium(self):
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏负向的词语", "睡不着"),
            sig("心情倾向", "表达偏负向的词语", "没胃口"),
        ], DAY)
        self.assertEqual(len(out), 1)                 # 同类聚合一条，不刷屏
        self.assertEqual(out[0]["severity"], "medium")
        self.assertEqual(len(out[0]["signal_ids"]), 2)

    def test_loneliness_maps_to_visit(self):
        out = build_candidates("E001", [
            sig("孤独想念", "提及想念或逝去的亲人", "就我一个人"),
        ], DAY)
        self.assertEqual(out[0]["kind"], "visit")
        self.assertTrue(out[0]["create_task"])

    def test_language_detail_maps_to_followup(self):
        out = build_candidates("E001", [
            sig("语言细节", "话到嘴边想不起的迹象", "话到嘴边"),
        ], DAY)
        self.assertEqual(out[0]["kind"], "followup")

    def test_danger_does_not_create_task(self):
        """危险话术走已有预警通道，这里只标注——否则两套待办互相打架。"""
        out = build_candidates("E001", [
            sig("危险话术", "出现自伤表达，已升级核查人", "不想活"),
        ], DAY)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "urgent")
        self.assertFalse(out[0]["create_task"])
        self.assertEqual(out[0]["handled_by"], "alert")

    def test_history_signal_excluded(self):
        """昨天的信号不能变成今天的任务。"""
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏负向的词语", "难过", time_iso="2026-12-13T20:00:00"),
        ], DAY)
        self.assertEqual(out, [])

    def test_anchors_capped_at_three(self):
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏负向的词语", "难过"),
            sig("心情倾向", "表达偏负向的词语", "想哭"),
            sig("心情倾向", "表达偏负向的词语", "心烦"),
            sig("心情倾向", "表达偏负向的词语", "委屈"),
        ], DAY)
        self.assertEqual(len(out[0]["anchors"]), 3)   # 够回溯又不刷屏
        self.assertEqual(len(out[0]["signal_ids"]), 4)

    def test_order_is_priority(self):
        out = build_candidates("E001", [
            sig("语言细节", "话到嘴边想不起的迹象", "话到嘴边"),
            sig("孤独想念", "提及想念或逝去的亲人", "就我一个人"),
            sig("危险话术", "出现自伤表达", "不想活"),
            sig("心情倾向", "表达偏负向的词语", "难过"),
        ], DAY)
        self.assertEqual([c["kind"] for c in out],
                         ["urgent", "comfort", "visit", "followup"])

    def test_empty_signals_return_empty(self):
        self.assertEqual(build_candidates("E001", [], DAY), [])
        self.assertEqual(build_candidates("E001", None, DAY), [])

    def test_accepts_dict_signals(self):
        """Java 侧回传/夹具可能是 dict，纯函数要兼容。"""
        out = build_candidates("E001", [{
            "signal_id": "X1", "signal_type": "孤独想念",
            "content": "提及想念", "source_anchor": "想念",
            "source_time": DAY + "T10:00:00",
        }], DAY)
        self.assertEqual(out[0]["kind"], "visit")
        self.assertEqual(out[0]["signal_ids"], ["X1"])

    def test_candidate_id_is_stable_per_day(self):
        """幂等键：同老人同 kind 同一天，id 必须一致，Java 才能靠它去重。"""
        a = build_candidates("E001", [sig("孤独想念", "提及想念", "想念")], DAY)
        b = build_candidates("E001", [sig("孤独想念", "提及想念", "想念")], DAY)
        self.assertEqual(a[0]["candidate_id"], b[0]["candidate_id"])
        self.assertEqual(a[0]["candidate_id"], "CARE-E001-visit-" + DAY)

    def test_medication_anchor_maps_to_medication(self):
        """锚点落在用药上 → 用药待办，不是认知关注。护理员看到"忘了吃药"该去提醒服药。"""
        out = build_candidates("E001", [
            sig("语言细节", "用药遗漏的迹象", "忘了吃药"),
        ], DAY)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "medication")
        self.assertEqual(out[0]["severity"], "medium")
        self.assertTrue(out[0]["create_task"])
        self.assertEqual(out[0]["candidate_id"], "CARE-E001-medication-" + DAY)

    def test_medication_and_cognitive_are_separate(self):
        """用药和认知是两件事：同一天各建一条，不能互相覆盖。"""
        out = build_candidates("E001", [
            sig("语言细节", "用药遗漏的迹象", "忘了吃药"),
            sig("语言细节", "话到嘴边想不起的迹象", "话到嘴边"),
        ], DAY)
        self.assertEqual([c["kind"] for c in out], ["medication", "followup"])

    def test_medication_sorts_before_comfort(self):
        out = build_candidates("E001", [
            sig("心情倾向", "表达偏负向的词语", "难过"),
            sig("语言细节", "用药遗漏的迹象", "没吃药"),
        ], DAY)
        self.assertEqual([c["kind"] for c in out], ["medication", "comfort"])


class ServiceLayerTest(unittest.TestCase):

    def test_reviewer_can_read_candidates(self):
        svc = DemoService()
        svc.signals["E001"] = [sig("心情倾向", "表达偏负向的词语", "难过")]
        res = svc.care_candidates(REVIEWER, "E001", DAY)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["count"], 1)

    def test_family_denied(self):
        svc = DemoService()
        with self.assertRaises(Exception):
            svc.care_candidates(FAMILY, "E001", DAY)

    def test_no_signals_is_zero_not_unmeasured(self):
        """信号表是代码算的，空就是 0 条；不写"未采集"混淆。"""
        svc = DemoService()
        res = svc.care_candidates(REVIEWER, "E999", DAY)
        self.assertEqual(res["count"], 0)
        self.assertEqual(res["candidates"], [])


if __name__ == "__main__":
    unittest.main()
