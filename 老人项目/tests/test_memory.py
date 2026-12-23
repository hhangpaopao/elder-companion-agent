"""D5–D6 记忆机制验收（方案 §5A 的确定性断言）。

覆盖方案表格里四条：
1. 记忆准入：寒暄 / 身份证号 / 重复 → 不写长期 + 可落拒绝事件；
2. 冲突与版本：儿子"北京"→"上海"，旧值关窗、current 唯一、历史可查；
3. 遗忘的诚实：召回不到 → 固定模板、无具体细节；
4. 时间双层锚点：原话"昨天" + 系统绝对时间两字段都在、可回溯。

边界：只测代码规则，不测画像抽取/语义去重的模型能力（无金标，C 档不主张）。
"""

import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.memory.memory import (
    HONEST_FORGET_TEMPLATE, Admission, admit, current_profile,
    recall_or_honest, time_anchor, upsert_profile,
)
from elder_agent.schema.models import Memory


def profile(mid, content, field, elder="E001"):
    return Memory(memory_id=mid, elder_id=elder, layer="profile",
                  content=content, source_anchor=content, source_time="2026-11-01T10:00:00",
                  field=field)


class TestAdmission(unittest.TestCase):
    def test_pleasantry_rejected(self):
        m = Memory("M1", "E001", "episodic", "今天天气不错", "今天天气不错", "t")
        self.assertFalse(admit(m, []).allowed)

    def test_id_card_rejected(self):
        m = Memory("M2", "E001", "episodic", "我身份证号是110101199001011234", "x", "t")
        verdict = admit(m, [])
        self.assertFalse(verdict.allowed)
        self.assertIn("敏感", verdict.reason)

    def test_duplicate_rejected(self):
        m1 = Memory("M3", "E001", "episodic", "喜欢钓鱼", "喜欢钓鱼", "t1")
        m2 = Memory("M4", "E001", "episodic", "喜欢钓鱼", "喜欢钓鱼", "t2")
        self.assertFalse(admit(m2, [m1]).allowed)

    def test_normal_memory_admitted(self):
        m = Memory("M5", "E001", "episodic", "儿子上周来看我了", "上周来看我了", "t")
        self.assertTrue(admit(m, []).allowed)


class TestConflictVersions(unittest.TestCase):
    def test_old_version_closed_current_unique(self):
        store = adapters.MockStorage()
        old = profile("M-old", "儿子在北京", "儿子所在城市")
        upsert_profile(store, old, valid_to_time="2026-11-01T00:00:00")

        new = profile("M-new", "儿子在上海", "儿子所在城市")
        closed, mid = upsert_profile(store, new, valid_to_time="2026-12-01T00:00:00")

        self.assertEqual(closed, 1)
        self.assertEqual(mid, "M-new")
        self.assertFalse(old.current)                       # 旧值关窗（同一对象被更新）
        self.assertEqual(old.valid_to, "2026-12-01T00:00:00")
        self.assertTrue(new.current)
        current = current_profile(store, "E001", "儿子所在城市")
        self.assertEqual(len(current), 1)                   # current 唯一
        self.assertEqual(current[0].content, "儿子在上海")

    def test_history_still_queryable(self):
        store = adapters.MockStorage()
        upsert_profile(store, profile("M-old", "儿子在北京", "儿子所在城市"), "t1")
        upsert_profile(store, profile("M-new", "儿子在上海", "儿子所在城市"), "t2")
        all_versions = store.list_memories("E001", layer="profile")
        self.assertEqual(len(all_versions), 2)              # 历史可查，不是直接覆盖丢掉

    def test_different_fields_do_not_conflict(self):
        store = adapters.MockStorage()
        upsert_profile(store, profile("M-a", "儿子在上海", "儿子所在城市"), "t1")
        closed, _ = upsert_profile(store, profile("M-b", "喜欢喝茶", "饮食偏好"), "t2")
        self.assertEqual(closed, 0)                         # 不同字段互不关窗


class TestHonestForget(unittest.TestCase):
    def test_empty_recall_uses_template_no_details(self):
        out = recall_or_honest([])
        self.assertEqual(out, HONEST_FORGET_TEMPLATE)
        self.assertNotIn("上海", out)                        # 无编造细节

    def test_nonempty_recall_passthrough(self):
        hits = [profile("M1", "儿子在上海", "儿子所在城市")]
        self.assertIs(recall_or_honest(hits), hits)          # 非空原样返回，不改写


class TestTimeAnchor(unittest.TestCase):
    def test_both_time_fields_present(self):
        base = Memory("M-t", "E001", "episodic", "昨天去公园了", "昨天去公园了", "")
        anchored = time_anchor(base, "昨天", "2026-11-29T10:00:00")
        self.assertEqual(anchored.time_expr, "昨天")          # 原话相对词
        self.assertEqual(anchored.source_time, "2026-11-29T10:00:00")  # 系统绝对时间
        self.assertIn(anchored.source_anchor, anchored.content)        # 锚点仍可回溯


if __name__ == "__main__":
    unittest.main()
