"""三页面数据视图（方案 §2.1）：后端给前端的数据契约，**不是前端 UI**。

三类身份三类页面，权限由 claim 代码判定：
- 老人页：对话 + 问往事；退住即停；只看自己的信息（A1/A2）；
- 家属页：只读**已审核发布**的周期报告，看不到日报/信号/锚点/逐字原文；
- 后台页（核查人）：日报 + 今日信号 + 锚点 + 内容摘要，锚点可展开原文逐字那一段；
  摘要只当导航，原文是真相源（反方④）。

纪律：查不到 = "生成中"，不返回空列表冒充"无数据"（§6B）。
"""

from dataclasses import dataclass

from elder_agent.security.identity import Claim, TokenError, can_access, check_in_gate, require_role


@dataclass
class ViewResult:
    view: str
    data: dict
    status: str = "ok"        # ok / rejected / generating
    reason: str = ""


def _claim(claim_data):
    return claim_data if isinstance(claim_data, Claim) else Claim.from_mapping(claim_data)


def elder_chat_view(claim_data, target_elder_id, messages, now=None):
    """老人页：在住 + 只看自己；退住/越权直接拒绝（不返回空列表）。"""
    claim = _claim(claim_data)
    if not check_in_gate(claim, now=now):
        return ViewResult("elder_chat", {}, "rejected", "退住或过期，对话已停")
    if not can_access(claim, target_elder_id):
        return ViewResult("elder_chat", {}, "rejected", "越权：只能访问自己的信息")
    # 坏输入防护：messages=None/非列表不当空崩，明确当空列表（不伪造数据）
    safe = messages if isinstance(messages, (list, tuple)) else []
    mine = [m for m in safe if isinstance(m, dict) and m.get("elder_id") == target_elder_id]
    return ViewResult("elder_chat", {"elder_id": target_elder_id, "messages": mine})


def family_report_view(claim_data, elder_id, reports):
    """家属页：只读已发布报告；不暴露锚点/逐字原文/日报/信号。"""
    claim = _claim(claim_data)
    require_role(claim, ("family",))
    if not can_access(claim, elder_id):
        return ViewResult("family", {}, "rejected", "越权：不是该老人的家属")
    published = [r for r in reports if r.elder_id == elder_id and r.status == "published"]
    if not published:
        return ViewResult("family", {}, "generating", "报告尚未审核发布（不是无数据）")
    from elder_agent.processor.report.report import family_view
    return ViewResult("family", {"reports": family_view(published, elder_id)})


def reviewer_dashboard_view(claim_data, elder_id, daily=None, signals=None,
                            summary="", now=None):
    """后台页：日报 + 今日信号 + 锚点 + 内容摘要；摘要导航，原文真相源。

    核查人可展开锚点看原文——data 里 evidence 带 origin（逐字原文），
    但只在后台页可见；家属页视图绝不返回 origin。
    """
    claim = _claim(claim_data)
    if not check_in_gate(claim, now=now):
        return ViewResult("reviewer_dashboard", {}, "rejected", "核查人身份过期或无效")
    require_role(claim, ("reviewer",))
    if not can_access(claim, elder_id):
        return ViewResult("reviewer_dashboard", {}, "rejected", "越权")
    if daily is None and not signals:
        return ViewResult("reviewer_dashboard", {}, "generating",
                          "日报与信号尚未生成（不是无数据）")
    evidence = []
    for s in (signals or []):
        evidence.append({
            "signal_id": getattr(s, "signal_id", ""),
            "type": getattr(s, "signal_type", ""),
            "anchor": getattr(s, "source_anchor", ""),
            "time": getattr(s, "source_time", ""),
            "origin": getattr(s, "origin", "") or getattr(s, "content", ""),
            "confirmed": bool(getattr(s, "confirmed", False)),
        })
    return ViewResult("reviewer_dashboard", {
        "elder_id": elder_id,
        "daily": daily,
        "today_signals": evidence,
        "summary": summary + "【摘要仅为导航，锚点原文是真相源】" if summary else "",
    })
