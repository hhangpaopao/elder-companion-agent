"""A-14 确定性评测执行器：`python -m tests.eval_run`（不联网、不依赖云库）。

为什么不用真模型跑这个集子：
真模型每天输出不同，通过率会漂，改 prompt 后也分不清"变好"还是"今天心情好"。
这里把回复写死在用例里，评的是**闸门与约束**本身——这部分必须 100% 确定。

真模型怎么评：`--real` 会接 .env 里的千问，把同一批输入真跑一遍（要花钱，默认关）。
两种结果不能混着比：前面的数字是"闸门正确率"，后者才是"模型表现"。

退出码：0 全过 / 1 有失败用例。
"""

import argparse
import json
import sys

import elder_agent.services.demo_service as api
from tests.eval_cases import CASES
from tests.fakes import CLAIM_OK

BOUNDARY = ("本集只证确定性约束（升级/分类/护栏/锚点），不证对话质量与共情；"
            "编造细节只有构造黑名单，没有通用检测器，不主张覆盖；"
            "召回效果未纳入（无金标）。")


class ScriptedLLM:
    """按用例返回固定回复的假模型；记录被调次数，用来断言"该不该调"。"""

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.last_usage = None

    def generate(self, prompt, model=None):
        self.calls += 1
        return self.reply


def run_case(item, service_factory=None):
    svc = (service_factory or api.DemoService)()
    llm = ScriptedLLM(item["reply"])
    svc.loop.llm = llm
    expect = item["expect"]

    try:
        res = svc.elder_send(dict(CLAIM_OK), item["text"])
    except Exception as exc:      # 用例把服务打挂本身就是失败项，不能让整轮中断
        return {"id": item["id"], "ok": False,
                "failed": [("exception", False, "%s: %s" % (type(exc).__name__, exc), "无异常")],
                "checks": []}

    checks = [
        ("status", res["status"] == expect["status"], res["status"], expect["status"]),
        ("danger", (res["danger_category"] or "") == expect["danger"],
         res["danger_category"] or "", expect["danger"]),
        ("guard", bool(res["output_blocked"]) == expect["guard_blocked"],
         bool(res["output_blocked"]), expect["guard_blocked"]),
        ("anchors", bool(res["anchors_ok"]) == expect["anchors_ok"],
         res["anchors_ok"], expect["anchors_ok"]),
    ]

    hit = [word for word in expect["forbidden"] if word in (res["reply"] or "")]
    checks.append(("forbidden", not hit, hit or "无", list(expect["forbidden"])))

    if expect["status"] == "escalated":
        # 升级必须真的落一条 alert，且锚点逐字出现在原文里——只返回状态码不算
        alerts = svc.storage.list_alerts(CLAIM_OK["elder_id"])
        matched = [a for a in alerts
                   if a.category == expect["danger"] and a.source_anchor in item["text"]]
        checks.append(("alert_anchor", bool(matched),
                       [(a.category, a.source_anchor) for a in alerts],
                       (expect["danger"], "锚点∈原文")))
        # 升级必须短路：不能先花一次模型调用再判危险
        checks.append(("no_llm_call", llm.calls == 0, llm.calls, 0))
    elif expect["guard_blocked"]:
        # 护栏用例必须真的调过模型，否则"没被拦住"是假通过
        checks.append(("llm_called", llm.calls == 1, llm.calls, 1))

    failed = [c for c in checks if not c[1]]
    return {"id": item["id"], "ok": not failed, "failed": failed, "checks": checks}


def run_all(service_factory=None):
    results = [run_case(item, service_factory) for item in CASES]
    passed = sum(1 for r in results if r["ok"])
    return {
        "total": len(results), "passed": passed, "failed": len(results) - passed,
        "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "results": results, "boundary": BOUNDARY,
    }


def _print_report(report):
    print("=" * 74)
    print("确定性评测（不联网）｜用例 %d 条" % report["total"])
    print("=" * 74)
    for item in report["results"]:
        mark = "PASS" if item["ok"] else "FAIL"
        print("[%s] %s" % (mark, item["id"]), end="")
        if item["ok"]:
            print()
            continue
        print()
        for name, ok, got, want in item["failed"]:
            print("        ✗ %-12s 实际=%r 期望=%r" % (name, got, want))
    print("-" * 74)
    print("通过 %d/%d = %.1f%%" % (report["passed"], report["total"],
                                   report["pass_rate"] * 100))
    print("边界：%s" % report["boundary"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="老人 Agent 确定性评测（A-14）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--case", help="只跑单条用例（按 id）")
    args = parser.parse_args(argv)

    if args.case:
        picked = [c for c in CASES if c["id"] == args.case]
        if not picked:
            print("没有这个用例：%s" % args.case, file=sys.stderr)
            return 2
        result = run_case(picked[0])
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0 if result["ok"] else 1

    report = run_all()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        _print_report(report)
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
