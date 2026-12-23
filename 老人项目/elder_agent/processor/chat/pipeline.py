"""中期联调（D13）：对话 → 召回 → 心理分析 → 日报，一次跑通。

**不新增功能**：只串联已有模块（loop / retrieval / signals / daily），
记录断点、耗时、埋点配对，暴露问题——联调的价值就在这三张体检单上。

时效数字是 mock 模式下的代码路径耗时，**不是真实运行时效证据**（方案 §6B）：
真实首字/完整耗时要用云服务 + 千问 Key 实测，D20 回填。
"""

import time
from dataclasses import dataclass, field

import elder_agent.adapters.adapters as adapters
from elder_agent.memory.daily import build_daily_report
from elder_agent.security.events import pairing_ok
from elder_agent.security.identity import Claim
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.memory.signals import extract_signals


@dataclass
class PipelineReport:
    status: str
    elder_id: str
    loop: object = None
    signals: list = field(default_factory=list)
    daily: object = None
    timings_ms: dict = field(default_factory=dict)
    checkpoint_steps: list = field(default_factory=list)
    pairing: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)


def run_pipeline(claim_data, user_text, session_id, date, time_iso,
                 utterance_map=None, storage=None, llm=None, retriever=None):
    """跑一次全链路，返回报告 + 问题清单（不新增机制）。"""
    problems = []
    timings = {}
    storage = storage or adapters.MockStorage()
    claim = Claim.from_mapping(claim_data)

    t0 = time.perf_counter()
    lp = ConversationLoop(storage=storage, llm=llm, retriever=retriever)
    loop_result = lp.run(claim_data, user_text, session_id)
    timings["loop_ms"] = round((time.perf_counter() - t0) * 1000, 3)
    # escalated 是 A7 要求的正确终态（危险话术立即升级、跳过候选层），不是"未走通"；
    # 只有 rejected/error 才是问题。
    if loop_result.status in ("rejected", "error"):
        problems.append("Loop 被拒/出错：%s / %s" % (loop_result.status, loop_result.reason))
    if loop_result.retrieval_error:
        problems.append("检索降级：%s" % loop_result.retrieval_error)

    t1 = time.perf_counter()
    extracted = extract_signals(user_text, time_iso, claim.elder_id)
    timings["signals_ms"] = round((time.perf_counter() - t1) * 1000, 3)

    t2 = time.perf_counter()
    daily = build_daily_report(
        claim.elder_id, date, [e.signal for e in extracted],
        utterance_map=utterance_map,
        turn_count=1, memory_calls=len(loop_result.retrieval_steps),
    )
    timings["daily_ms"] = round((time.perf_counter() - t2) * 1000, 3)

    # 三张体检单：断点、埋点配对、锚点可回溯
    checkpoints = storage.load_checkpoints(session_id)
    pairing = pairing_ok(storage.list_events(session_id))
    if not pairing[0]:
        problems.append("埋点未配对：%s %s" % (pairing[1], pairing[2]))
    if any(not e.signal.source_anchor for e in extracted):
        problems.append("存在无锚点信号")
    timings["total_ms"] = round(sum(timings.values()), 3)

    return PipelineReport(
        status=loop_result.status, elder_id=claim.elder_id, loop=loop_result,
        signals=[e.signal for e in extracted], daily=daily, timings_ms=timings,
        checkpoint_steps=[cp.step for cp in checkpoints],
        pairing={"ok": pairing[0], "bad_call_id": pairing[1], "counts": pairing[2]},
        problems=problems,
    )
