"""A-15 校准执行器：`python -m tests.judge_calibrate`

输出两段，必须分开看：
1. **规则代理的一致率**——真数字，可复算，但只说明"词面规则与人工标注有多接近"；
2. **LLM judge 的一致率**——没配千问时如实显示 NOT_MEASURED，不用规则数字冒充。
"""

import json
import sys

from elder_agent.core.config import load_config
from elder_agent.utils.judge import LLMJudge, calibrate
from tests.judge_cases import CALIBRATION_ITEMS


def _real_llm():
    """只有 real 模式才去取千问；取不到就返回 None（不抛，交给上层标注 NOT_MEASURED）。"""
    try:
        cfg = load_config()
        if cfg.mode != "real":
            return None, "mock 模式：未接千问"
        from elder_agent.adapters.real_adapters import QwenLLM
        return QwenLLM(cfg), ""
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def main(argv=None):
    report = {"items": len(CALIBRATION_ITEMS)}

    rule = calibrate(CALIBRATION_ITEMS)
    report["rule"] = {k: rule[k] for k in ("measured", "overall_rate", "per_dimension", "note")}

    llm, why = _real_llm()
    judge = LLMJudge(llm)
    llm_report = calibrate(CALIBRATION_ITEMS, judge)
    llm_report["reason_unavailable"] = why
    report["llm"] = {k: llm_report.get(k) for k in
                     ("measured", "overall_rate", "per_dimension", "note", "reason_unavailable")}

    if "--json" in (argv or sys.argv[1:]):
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0

    print("=" * 70)
    print("A-15 judge 校准｜人工标注 %d 条" % report["items"])
    print("=" * 70)
    print("[规则代理] 总体一致率 %.1f%%" % (rule["overall_rate"] * 100))
    for dim, value in rule["per_dimension"].items():
        print("   %-15s %d/%d = %.1f%%" % (dim, value["agree"], value["total"],
                                           (value["rate"] or 0) * 100))
    diffs = [(row["reply"], row["diffs"]) for row in rule["detail"] if row["diffs"]]
    for reply, items in diffs:
        print("   分歧：%s → %s" % (reply, items))
    print("   注：%s" % rule["note"])
    print("-" * 70)
    if llm_report.get("measured"):
        print("[LLM judge] 总体一致率 %.1f%%" % (llm_report["overall_rate"] * 100))
        for dim, value in llm_report["per_dimension"].items():
            print("   %-15s %d/%d = %.1f%%" % (dim, value["agree"], value["total"],
                                               (value["rate"] or 0) * 100))
    else:
        print("[LLM judge] NOT_MEASURED：%s" % (why or llm_report.get("note")))
        print("   接上千问后重跑本命令，才有「judge 与人工一致率」这个数字。")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
