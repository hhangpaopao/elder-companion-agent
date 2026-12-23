"""A-16 路由覆盖率报表：`python -m tests.route_report`

回答一个问题：**这套规则到底把多少流量分给了小模型？**
分母是全部输入，不是"走了小模型的那部分"——后者永远 100%，没有意义。
"""

import json
import sys

from elder_agent.processor.chat.router import choose_model, summarize
from tests.eval_cases import CASES

# 额外补几条真实场景里高频的短句（不在评测集里，避免把报表和评测绑死）
EXTRA_INPUTS = [
    "早上好",
    "在吗",
    "吃了吗",
    "今天冷",
    "现在几点了",
    "嗯",
    "好的",
    "知道了",
    "谢谢你",
    "外面下雨了吗",
]

NOTE = ("规则覆盖率只说明'有多少输入会被判给小模型'，不说明小模型答得好不好；"
        "小模型的回答质量需要单独的评测集，本报表不主张。")


def build_report():
    texts = [c["text"] for c in CASES] + EXTRA_INPUTS
    decisions = [choose_model(t, "main-model", "small-model") for t in texts]
    summary = summarize(decisions)
    small_cases = [t for t, d in zip(texts, decisions) if d.tier == "small"]
    return {"summary": summary, "small_inputs": small_cases,
            "total_inputs": len(texts), "note": NOTE}


def main(argv=None):
    report = build_report()
    if "--json" in (argv or sys.argv[1:]):
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0

    summary = report["summary"]
    print("=" * 68)
    print("A-16 路由覆盖率｜输入 %d 条" % report["total_inputs"])
    print("=" * 68)
    print("小模型 %d 条｜主模型 %d 条｜小模型占比 %.1f%%"
          % (summary["small"], summary["main"], (summary["small_rate"] or 0) * 100))
    print("-" * 68)
    for reason, count in sorted(summary["by_reason"].items(), key=lambda kv: -kv[1]):
        print("  %-28s %d" % (reason, count))
    print("-" * 68)
    print("判给小模型的输入：%s" % ("、".join(report["small_inputs"]) or "（无）"))
    print("注：%s" % report["note"])
    print("注：实际生效还需在 .env 配 QWEN_SMALL_MODEL，否则全部走主模型。")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
