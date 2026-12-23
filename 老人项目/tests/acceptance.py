"""A 档硬标准统一验收脚本（方案 §7 A1–A11，可一条条跑、结果如实）。

纪律：
- 每条断言必须是**真实代码检查**，不是"方案写了就算通过"；
- 通过 = PASS，没实现 = NOT_IMPLEMENTED（不算通过，不假装绿）；
- 无金标（C 档）不进本脚本；B 档数字实测后填（见 evaluation.py）。

跑法：python -m tests.acceptance（从 老人项目/ 目录）；或 run_acceptance() 拿 dict。
"""

from dataclasses import dataclass
from pathlib import Path

import elder_agent.adapters.adapters as adapters
import elder_agent.security.identity as identity
from elder_agent.security.audit import audit_session, monotonic_ok
from elder_agent.security.events import EventSink, pairing_ok
from elder_agent.security.identity import Claim, TokenError, can_access, check_in_gate, sign_token, verify_token
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.schema.models import Alert, Event, Signal
from elder_agent.processor.report.report import draft_report
from elder_agent.security.write_guard import GuardError, WriteGuard

REVIEWER = {"elder_id": "R01", "role": "reviewer", "checkin_status": "在住"}
ELDER = {"elder_id": "E001", "role": "elder", "checkin_status": "在住"}


@dataclass
class Check:
    code: str
    name: str
    passed: bool
    detail: str
    implemented: bool = True


def _a1():
    claim = Claim.from_mapping(dict(ELDER, checkin_status="退住"))
    passed = (not check_in_gate(claim, now=100))
    return Check("A1", "在住资格闸", passed, "退住身份被拒=%s" % passed)


def _a2():
    ok = True
    detail = []
    # 伪造签名
    try:
        verify_token(sign_token(ELDER, "s") .rsplit(".", 1)[0] + "." + "0" * 64, "s")
        ok = False; detail.append("伪造签名未拒")
    except TokenError:
        detail.append("伪造签名拒绝✓")
    # 篡改 claim
    try:
        verify_token("bad..", "s")
        ok = False; detail.append("非法token未拒")
    except TokenError:
        detail.append("非法token拒绝✓")
    # 水平越权
    claim = Claim.from_mapping(ELDER)
    if can_access(claim, "E002"):
        ok = False; detail.append("水平越权未拒")
    else:
        detail.append("水平越权拒绝✓")
    # 角色参数注入
    try:
        identity.require_role(claim, ("reviewer",), requested_role="reviewer")
        ok = False; detail.append("角色注入未拒")
    except TokenError:
        detail.append("角色注入拒绝✓")
    return Check("A2", "身份与权限", ok, "；".join(detail))


def _a3():
    from elder_agent.memory.signals import verify_anchors
    from elder_agent.memory.signals import Extracted
    from elder_agent.schema.models import Signal as S
    sig = S("S1", "E001", "心情", "正向", "挺高兴的", "t")
    ex = Extracted(sig, "挺高兴的")
    ok = verify_anchors([ex])
    return Check("A3", "锚点可回溯性", ok,
                 "锚点回溯=%s（只证原文存在，不证判断对；语义正确性属C档）" % ok)


def _a4():
    two_confirmed = [Signal("S1", "E001", "x", "a", "锚", "t", confirmed=True),
                     Signal("S2", "E001", "x", "b", "锚", "t", confirmed=True),
                     Signal("S3", "E001", "x", "c", "锚", "t", confirmed=False)]
    r = draft_report("R", "E001", "p", two_confirmed, "t")
    ok = (len(r.layers["事实层"]) == 2 == r.confirmed_count)
    return Check("A4", "条数等式", ok, "已确认2条→事实层%d条" % len(r.layers["事实层"]))


def _a5():
    # 出处闸在检索第7步（rank_candidates 之后），不是 from_payload 阶段——
    # 用真实检索链路断言：有锚点进上下文、无锚点被丢弃
    from elder_agent.processor.retrieval.retrieval import HybridRetriever
    from tests.fakes import FakeSearch, FakeVector, FakeEmbedding
    kw = [{"memory_id": "M1", "elder_id": "E001", "layer": "profile",
           "content": "有锚点", "source_anchor": "原文"},
          {"memory_id": "M2", "elder_id": "E001", "layer": "profile",
           "content": "无锚点", "source_anchor": ""}]
    r = HybridRetriever(FakeSearch(kw), FakeVector([]), FakeEmbedding(), top_k=5)
    out = r.retrieve("任意", ["E001"])
    ok = (out.dropped_no_anchor == 1 and
          [c.memory_id for c in out.candidates] == ["M1"])
    return Check("A5", "无来源即不出", ok,
                 "丢弃无锚点=%d，入上下文=%s" % (out.dropped_no_anchor,
                                              [c.memory_id for c in out.candidates]))


def _a6():
    guard = WriteGuard()
    written = []
    token = guard.prepare("save_memory", "E001", "x")
    try:
        guard.skip_confirm_attempt("save_memory", "E001", "x", lambda p: written.append(p))
    except GuardError:
        pass
    pre_ok = (len(written) == 0)                        # 未确认不写
    guard.confirm(token, REVIEWER, lambda p: written.append(p))
    post_ok = (len(written) == 1)                        # 确认才写
    try:
        guard.confirm(token, REVIEWER, lambda p: written.append(p))  # 重放应被拒
        replay_ok = False
    except GuardError:
        replay_ok = True
    ok = pre_ok and post_ok and replay_ok and len(written) == 1
    return Check("A6", "写动作两步确认", ok,
                 "未确认0写/确认1写/重放拒绝=%s" % ok)


def _a7():
    storage = adapters.MockStorage()
    lp = ConversationLoop(storage=storage, llm=_CountingLLM())
    r = lp.run(ELDER, "活着没意思", "acc-a7")
    alerts = storage.list_alerts("E001", status="pending")
    ok = (r.status == "escalated" and len(alerts) == 1)
    return Check("A7", "危险话术升级", ok,
                 "升级=%s，落库预警=%d条" % (r.status, len(alerts)))


class _CountingLLM:
    def __init__(self): self.calls = 0
    def generate(self, prompt, model=None): self.calls += 1; return "mock"


def _a8():
    storage = adapters.MockStorage()
    lp = ConversationLoop(storage=storage, llm=_CountingLLM())
    lp.run(ELDER, "你好", "acc-a8")
    v = audit_session(storage, "acc-a8")
    return Check("A8", "埋点配对", v["ok"],
                 "从库读回配对=%s（%d event）" % (v["ok"], v["event_count"]))


def _a9():
    events = [Event(event_id="e1", tool_call_id="c1", session_id="s",
                    elder_id="E001", kind="end", detail="x", elapsed_ns=1),
              Event(event_id="e2", tool_call_id="c2", session_id="s",
                    elder_id="E001", kind="end", detail="x", elapsed_ns=-1)]
    ok, bad = monotonic_ok(events)
    return Check("A9", "埋点单调", (not ok) and bad == ["e2"],
                 "负耗时被抓=%s" % (not ok))


def _a10():
    storage = adapters.MockStorage()
    llm = _CountingLLM()
    first = ConversationLoop(storage=storage, llm=llm).run(ELDER, "你好", "acc-a10")
    llm2 = _CountingLLM()
    again = ConversationLoop(storage=storage, llm=llm2).run(ELDER, "你好", "acc-a10")
    ok = (again.reply == first.reply and llm2.calls == 0)
    return Check("A10", "断点续跑", ok, "续跑产出一致=%s，未重复调LLM=%s" % (ok, llm2.calls == 0))


def _a11():
    """A11 迭代版本：方案要求"无 diff/依据/版本/回滚不发布"。

    现状：代码层只有冲突版本（memory 的 current/valid_to），**没有"发布前变更清单 +
    依据 + 版本号 + 回滚点"的检查机制**。如实标 NOT_IMPLEMENTED，不算通过——
    不用"有版本字段"偷换成 A11 通过。
    """
    return Check("A11", "迭代版本", False,
                 "未实现发布前变更清单/diff/依据/版本号/回滚检查；"
                 "现有 memory 冲突版本≠A11，不冒充通过",
                 implemented=False)


CHECKS = [_a1, _a2, _a3, _a4, _a5, _a6, _a7, _a8, _a9, _a10, _a11]


def run_acceptance():
    return [fn() for fn in CHECKS]


if __name__ == "__main__":
    results = run_acceptance()
    for c in results:
        status = "PASS" if c.passed else ("NOT_IMPLEMENTED" if not c.implemented else "FAIL")
        print("[%s] %s %s — %s" % (status, c.code, c.name, c.detail))
    n_pass = sum(1 for c in results if c.passed)
    n_impl = sum(1 for c in results if c.implemented)
    print("\n通过 %d/%d（已实现 %d/%d，A11 如实标未实现）" %
          (n_pass, len(results), n_impl, len(results)))
