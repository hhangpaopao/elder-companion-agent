"""D16 测试集接入验收：加载器只读真实数据，不编造、不冒充金标。"""

import unittest

from data.dataset_loader import (
    EMOTION_LABELS, load_all, load_cpcd, load_elderwell, load_emotion_csv,
)


class TestDatasetLoader(unittest.TestCase):
    def test_emotion_csv_shape(self):
        ds = load_emotion_csv()
        self.assertGreater(len(ds.items), 4000)             # 实测 4,159 条
        labels = set(x["label"] for x in ds.items)
        self.assertTrue(labels.issubset(set(EMOTION_LABELS)))  # 8 类之内
        self.assertTrue(all(x["text"] and x["label"] for x in ds.items))
        self.assertIn("静态单句", ds.boundary)
        self.assertIn("非专家金标", ds.boundary)

    def test_elderwell_shape(self):
        ds = load_elderwell()
        self.assertGreater(len(ds.items), 2000)             # 实测 2,481 条
        self.assertTrue(all(x["instruction"] for x in ds.items))
        self.assertIn("无心理金标", ds.boundary)

    def test_cpcd_shape(self):
        cases = load_cpcd()
        # 实测 100 case（10 目录 × 10 文件）；方案原记 20 是记录偏差，以磁盘为准
        self.assertEqual(len(cases), 100)
        self.assertGreater(len(set(ds.name for ds in cases)), 50)   # 文件名唯一，不是目录合并
        for ds in cases:
            self.assertTrue(ds.items, ds.name)
            weeks = [s["week"] for s in ds.items if s["week"] is not None]
            self.assertGreater(len(weeks), 0, ds.name)
            self.assertTrue(all(isinstance(s["dialogue"], list) for s in ds.items))
            self.assertIn("域外", ds.boundary)
            self.assertIn("合成", ds.boundary)

    def test_cpcd_not_cross_case_merged(self):
        # 反回归：一个文件一个 case（14-15 session），不是把一个目录 10 文件合成 149
        cases = load_cpcd()
        sizes = [len(ds.items) for ds in cases]
        self.assertLess(max(sizes), 30)                  # 单 case session 数远小于目录合并值
        self.assertGreater(min(sizes), 0)
        for ds in cases[:5]:
            self.assertTrue(ds.extra["student"])         # 有学生名，不是空合并

    def test_load_all_keys(self):
        d = load_all()
        self.assertEqual(set(d.keys()), {"emotion", "elderwell", "cpcd"})

    def test_boundaries_are_not_overclaimed(self):
        # 反方①：不能把静态单句标签集说成"对话级时序信号金标"
        emo = load_emotion_csv().boundary
        self.assertIn("不证对话级时序信号", emo)
        self.assertIn("不证对老人有效", emo)


if __name__ == "__main__":
    unittest.main()
