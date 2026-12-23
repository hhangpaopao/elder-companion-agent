"""B 档评测框架（方案 §7）：基础情绪分类 P/R + CPCD 跨周机制观测。

纪律（反方①/§7 B 档）：
- **P/R 必须由真实分类器在真实标签上跑出来才算数字**；千问 Key 未给 → 分类器未接入 →
  明确输出 "NOT_MEASURED"，不用 mock 占位串、不用规则硬凑一个 P/R 冒充实测；
- 口径固定：静态单句 8 类基础情绪，宏平均 P/R；域外非老人、人工标签非专家金标，
  只证静态基础情绪分类，不证对话级时序信号、不证对老人有效（C 档不主张）；
- pass^k / consistency 按定义实现，k=3；没有 k 次实测则标未采集；
- CPCD 跨周机制观测用 BaselineTracker（纯代码）真实跑，不依赖模型；
  域外学生+合成，只证机制跑通、不证老人效果。
"""

from dataclasses import dataclass
from collections import defaultdict

from data.dataset_loader import EMOTION_LABELS, load_cpcd, load_emotion_csv
from elder_agent.memory.signals import BaselineState, BaselineTracker


@dataclass
class PRResult:
    measured: bool
    macro_precision: object = None      # 未实测为 None，不编 0
    macro_recall: object = None
    per_label: dict = None
    note: str = ""

    def as_dict(self):
        return {
            "measured": self.measured,
            "macro_precision": self.macro_precision,
            "macro_recall": self.macro_recall,
            "per_label": self.per_label or {},
            "note": self.note,
        }


def evaluate_emotion_classifier(classifier=None):
    """在 4,159 条静态单句上算 8 类宏平均 P/R。

    classifier: 可调用对象，入参 text → 返回标签字符串；None = 未接入 → NOT_MEASURED。
    真实环境由千问实现并注入；这里不内置任何"假装是模型"的规则分类器。
    """
    ds = load_emotion_csv()
    if classifier is None:
        return PRResult(False, note="NOT_MEASURED：千问未接入（env 无 Key），"
                                   "无真实分类器；不拿 mock 占位串算 P/R 冒充实测。"
                                   "数据已就位 %d 条，接模型后重跑。" % len(ds.items))
    tp = defaultdict(int); fp = defaultdict(int); fn = defaultdict(int)
    for item in ds.items:
        gold = item["label"]
        try:
            pred = classifier(item["text"])
        except Exception as exc:
            return PRResult(False, note="分类器抛错，评测中止：%s" % exc)
        if pred == gold:
            tp[gold] += 1
        else:
            fp[pred] += 1; fn[gold] += 1
    per = {}
    ps, rs = [], []
    for label in EMOTION_LABELS:
        p = tp[label] / (tp[label] + fp[label]) if (tp[label] + fp[label]) else 0.0
        r = tp[label] / (tp[label] + fn[label]) if (tp[label] + fn[label]) else 0.0
        per[label] = {"precision": round(p, 4), "recall": round(r, 4),
                      "support": tp[label] + fn[label]}
        ps.append(p); rs.append(r)
    return PRResult(True, round(sum(ps) / len(ps), 4), round(sum(rs) / len(rs), 4),
                    per, "实测：静态单句 8 类人工标签；域外非老人、非专家金标，"
                         "只证基础情绪分类，不证对话级信号/老人效果")


def pass_at_k(trace_fn, k=3):
    """pass^k：k 次全部成功的概率（定义如此，不是一致率）。无 k 次实测 → 未采集。"""
    if not callable(trace_fn):
        return {"measured": False, "note": "未采集：未提供 k 次运行轨迹，不编 pass^k"}
    runs = [bool(trace_fn()) for _ in range(k)]
    return {"measured": True, "k": k, "pass_hat_k": 1.0 if all(runs) else 0.0,
            "runs": runs, "note": "k 次全成功=1，否则=0（标准定义）"}


def observe_cpcd_weeks(max_cases=20):
    """CPCD 跨周机制观测：用 BaselineTracker 真跑 stress_level 序列。

    只观测"机制能不能跑"（检出上升、基线是否被带偏），不主张对老人有效。
    """
    cases = load_cpcd()[:max_cases]
    results = []
    for ds in cases:
        levels = [s["stress_level"] for s in ds.items if s["stress_level"] is not None]
        if len(levels) < 3:
            continue
        tracker = BaselineTracker()
        state = BaselineState([])
        detected = []
        for i, lv in enumerate(levels):
            abnormal, state = tracker.update(state, lv)
            if abnormal:
                detected.append(i + 1)
        results.append({
            "case": ds.name,
            "weeks": len(levels),
            "first_half_mean": round(sum(levels[:len(levels)//2]) / max(1, len(levels)//2), 2),
            "second_half_mean": round(sum(levels[len(levels)//2:]) / max(1, len(levels)-len(levels)//2), 2),
            "baseline_triggered_count": len(detected),
            "baseline": round(state.mean, 2),
        })
    return {
        "measured": True,
        "case_count": len(results),
        "cases": results,
        "note": "CPCD 域外（大学生）+合成；只证跨周机制跑通，不证老人效果；"
                "基线防漂移代码规则见 signals.BaselineTracker",
    }


def evaluation_summary():
    """总览：P/R 未实测如实标；CPCD 机制观测可真跑。"""
    return {
        "emotion_pr": evaluate_emotion_classifier().as_dict(),
        "cpcd_weeks": observe_cpcd_weeks(),
        "pass_k": pass_at_k(None),
        "boundary": "能力层只到静态基础情绪分类（有真实标签但域外）；"
                    "对话级时序信号与老人效果零金标，C 档不主张",
    }
