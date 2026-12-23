"""运行时效埋点（方案 §6B）。

口径固定（设计目标，不是实测值）：
- 回答：首字 ≤3s、完整 ≤8s；
- 日报：单份 ≤2min、定点前完成；
- 周期报告：草拟 ≤5min（人工审核段只记录不承诺）；
- 查看：信号落库→可见 ≤10s、页面加载 ≤2s。

纪律（回应反方第③条 + §6B 三条约束）：
- 耗时用 time.perf_counter_ns，墙钟只画时间线；
- **mock 模式的耗时一律标 NA（"未采集"），不算 pass、不冒充真实时效证据**——
  只有 real 模式（真连云 + 真模型）的观测才判 pass/fail；
- 口径固定，数字可改但不许临时换算法刷分；
- 人工环节（审核）只记录时长，不判达标。
"""

from dataclasses import dataclass

# 口径固定：metric -> (目标秒数, 是否人工环节)
TARGETS = {
    "answer.first_token": (3.0, False),
    "answer.full": (8.0, False),
    "daily.generate": (120.0, False),
    "report.draft": (300.0, False),
    "report.review": (None, True),        # 人工环节：只记录，不判达标
    "signal.visible": (10.0, False),
    "page.load": (2.0, False),
}


@dataclass
class TimingRecord:
    metric: str
    elapsed_ns: int
    mode: str                  # mock / real
    target_sec: object = None  # None = 人工环节无硬值

    def verdict(self):
        """返回 (status, target, seconds)。mock 一律 NA，不冒充真实时效。"""
        target, is_human = TARGETS.get(self.metric, (None, False))
        seconds = self.elapsed_ns / 1e9
        if self.mode != "real":
            return "NA(mock-未采集)", target, seconds
        if is_human or target is None:
            return "recorded(人工环节不判达标)", None, seconds
        return ("pass" if seconds <= target else "fail"), target, seconds


class TimingCollector:
    """收集时效记录；关键路径埋点调用 record()。不自己 perf_counter——由调用方传起止。"""

    def __init__(self, mode="mock"):
        self.mode = mode
        self.records = []

    def record(self, metric, start_ns, end_ns):
        if metric not in TARGETS:
            raise ValueError("未知时效口径：%s（不许临时加指标刷分）" % metric)
        if end_ns < start_ns:
            raise ValueError("时效非单调：end < start（A9 单调断言失败）")
        rec = TimingRecord(metric, end_ns - start_ns, self.mode, TARGETS[metric][0])
        self.records.append(rec)
        return rec

    def summary(self):
        """汇总：mock 模式全部 NA，明确无真实时效证据。"""
        out = {}
        for rec in self.records:
            status, target, sec = rec.verdict()
            out[rec.metric] = {
                "status": status,
                "target_sec": target,
                "observed_sec": round(sec, 6),
            }
        return out

    @property
    def has_real_evidence(self):
        """是否有真实时效证据（供 §7 回填时判断，mock 恒 False）。"""
        return self.mode == "real" and any(
            r.verdict()[0] in ("pass", "fail") for r in self.records
        )
