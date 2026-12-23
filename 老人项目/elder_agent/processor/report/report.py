"""周期报告 + 核查人审核发布（D14，方案 §3 功能4 / §6B 时效分段）。

- 四层结构：**事实层 / 观察层 / 候选层 / 声明层**（非诊断、不主张正确性）；
- Agent 草拟草稿（记草拟耗时），核查人审核后发布，**家属只读已发布版本**；
- 审核是**人工环节**：只记录与提醒，不假装能保证处理时限（§6B 分两段埋点）；
- 候选层标"未证实"，声明层写清边界——不把观察写成诊断。
"""

import time
from dataclasses import dataclass, field

from elder_agent.security.identity import Claim

LAYERS = ("事实层", "观察层", "候选层", "声明层")
DISCLAIMER = "本报告为日常陪伴观察，非诊断、不主张正确性；不构成医疗建议。"


@dataclass
class PeriodicReport:
    report_id: str
    elder_id: str
    period: str
    status: str = "draft"          # draft / pending_review / published / rejected
    layers: dict = field(default_factory=dict)
    draft_ms: float = 0.0          # 草拟耗时（代码埋点，实测数字）
    reviewer: str = ""
    reviewed_at: str = ""
    published_at: str = ""
    audit: list = field(default_factory=list)   # 审核留痕：动作/人/时间/意见
    confirmed_count: int = 0                   # A4：事实层条数 = 已确认信号数


def _require_reviewer(claim_data):
    """审核权限来自 token claim，不从前端参数取（身份信任根，§2.3）。"""
    claim = Claim.from_mapping(claim_data)
    if claim.role != "reviewer":
        raise PermissionError("审核需要核查人角色，当前 role=%s" % claim.role)
    return claim.elder_id


def draft_report(report_id, elder_id, period, signals, time_iso, baseline_mean=None):
    """Agent 草拟：四层结构；事实层挂锚点，候选层标未证实，声明层写死边界。"""
    t0 = time.perf_counter()
    # A4 条数等式：事实层只放**已确认**信号，报告条数 = 已确认信号数
    confirmed = [s for s in signals if s.confirmed]
    facts = [
        {"content": s.content, "anchor": s.source_anchor, "time": s.source_time}
        for s in confirmed
    ]
    layers = {
        "事实层": facts,
        "观察层": [
            "本期共记录 %d 条可回溯观察" % len(facts)
            + ("；个人基线均值 %.2f（仅个人历史）" % baseline_mean if baseline_mean is not None else "")
        ],
        "候选层": [{"content": s.candidate or "未证实", "status": "未证实"} for s in confirmed],
        "声明层": [DISCLAIMER],
    }
    report = PeriodicReport(
        report_id=report_id, elder_id=elder_id, period=period,
        layers=layers, draft_ms=round((time.perf_counter() - t0) * 1000, 3),
        audit=[{"action": "draft", "by": "agent", "time": time_iso}],
    )
    report.confirmed_count = len(confirmed)   # A4 断言用
    return report


def submit_for_review(report, claim_data, time_iso):
    if report.status != "draft":
        raise ValueError("只有草稿可提交审核，当前 %s" % report.status)
    reviewer = _require_reviewer(claim_data)
    report.status = "pending_review"
    report.audit.append({"action": "submit", "by": reviewer, "time": time_iso})
    return report


def approve(report, claim_data, time_iso, note=""):
    """发布：核查人审核通过。家属页只能看到 status=published 的版本。"""
    if report.status != "pending_review":
        raise ValueError("只有待审报告可发布，当前 %s" % report.status)
    reviewer = _require_reviewer(claim_data)
    report.status = "published"
    report.reviewer = reviewer
    report.reviewed_at = time_iso
    report.published_at = time_iso
    report.audit.append({"action": "approve", "by": reviewer, "time": time_iso, "note": note})
    return report


def reject(report, claim_data, time_iso, note=""):
    if report.status != "pending_review":
        raise ValueError("只有待审报告可驳回，当前 %s" % report.status)
    reviewer = _require_reviewer(claim_data)
    report.status = "rejected"
    report.reviewer = reviewer
    report.reviewed_at = time_iso
    report.audit.append({"action": "reject", "by": reviewer, "time": time_iso, "note": note})
    return report


def family_view(reports, elder_id):
    """家属页视图：只读已发布版本，且**不暴露锚点/逐字原文**（§2 家属页权限）。"""
    published = [r for r in reports
                 if r.elder_id == elder_id and r.status == "published"]
    return [
        {
            "report_id": r.report_id, "period": r.period,
            "事实层": [f["content"] for f in r.layers.get("事实层", [])],
            "观察层": r.layers.get("观察层", []),
            "候选层": r.layers.get("候选层", []),   # 保留内容，候选层自身已标"未证实"
            "声明层": r.layers.get("声明层", []),
        }
        for r in published
    ]
