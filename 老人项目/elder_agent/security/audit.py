"""埋点落库后的配对核查（方案 §6C 第5条 / §7 A8）。

D1 的 pairing_ok 只查内存池；D4 event 落 MySQL 后，必须能从库里读回再核查一遍——
否则"落库成功"不等于"配对正确"（上个项目 57 个未闭合 span 的教训）。

核查规则（与 events.pairing_ok 一致）：每个 tool_call_id 的 start 数 == end 数 + cancel 数。
额外检查：resume 后若有孤立 cancel/end（无对应 start）也算异常，一并报出。
"""

from elder_agent.security.events import pairing_ok


def audit_session(storage, session_id):
    """从 storage 读回 event 并核查配对。返回 dict：ok / reason / bad_call_id / counts。"""
    events = storage.list_events(session_id)
    # 先查孤儿 span：有 end/cancel 但无 start。必须在配对核查前查，
    # 否则 pairing_ok 会先因 start(0)≠end+cancel 返回失败，真实原因被掩盖。
    by_id = {}
    for ev in events:
        by_id.setdefault(ev.tool_call_id, set()).add(ev.kind)
    orphans = [
        cid for cid, kinds in by_id.items()
        if kinds & {"end", "cancel"} and "start" not in kinds
    ]
    if orphans:
        return {
            "ok": False,
            "reason": "孤儿 span（有 end/cancel 无 start）",
            "bad_call_id": orphans[0],
            "counts": None,
            "event_count": len(events),
        }
    ok, call_id, counts = pairing_ok(events)
    if not ok:
        return {
            "ok": False,
            "reason": "start ≠ end + cancel",
            "bad_call_id": call_id,
            "counts": counts,
            "event_count": len(events),
        }
    return {"ok": True, "reason": "配对通过", "bad_call_id": None,
            "counts": None, "event_count": len(events)}


def monotonic_ok(events):
    """A9 埋点单调：elapsed_ns ≥0；墙钟不被当耗时（有 elapsed 即 nanom：非负）。"""
    bad = [ev.event_id for ev in events
           if ev.elapsed_ns is not None and ev.elapsed_ns < 0]
    return (not bad), bad


def pairing_summary(storage, day, elder_id=None):
    """当天全部会话的配对汇总（A-07 观测健康面板）。

    原来 A8 只在测试里断言，线上没人看；未闭合 span 是上个项目踩过的坑（57 个），
    必须能随时列出来。只统计 start/end/cancel/error 四类，usage 等旁路事件不计入。
    """
    events = storage.list_events_by_day(day, elder_id=elder_id)
    counted = [ev for ev in events if ev.kind in ("start", "end", "cancel", "error")]

    by_call = {}
    for ev in counted:
        bucket = by_call.setdefault(ev.tool_call_id, {
            "tool_call_id": ev.tool_call_id,
            "session_id": ev.session_id,
            "elder_id": ev.elder_id,
            "detail": ev.detail or "",
            "start": 0, "end": 0, "cancel": 0, "error": 0,
        })
        if ev.kind in bucket:
            bucket[ev.kind] += 1

    unclosed, orphans, failed = [], [], []
    for cid, counts in by_call.items():
        starts = counts["start"]
        closes = counts["end"] + counts["cancel"] + counts["error"]
        if starts > 0 and closes == 0:
            unclosed.append({"tool_call_id": cid, "session_id": counts["session_id"],
                             "detail": counts["detail"]})
        if starts == 0:
            orphans.append({"tool_call_id": cid, "session_id": counts["session_id"],
                            "detail": counts["detail"]})
        if counts["cancel"] or counts["error"]:
            failed.append({"tool_call_id": cid, "cancel": counts["cancel"],
                           "error": counts["error"]})

    starts = sum(c["start"] for c in by_call.values())
    returns = sum(c["end"] for c in by_call.values())
    failures = sum(c["cancel"] + c["error"] for c in by_call.values())
    return {
        "status": "ok",
        "day": day,
        "elder_id": elder_id,
        "events": len(counted),
        "calls": len(by_call),
        "sessions": len({ev.session_id for ev in counted}),
        "starts": starts,
        "ends": returns,
        "failures": failures,
        # 分母用 start 数：没有 start 就无从谈成功率，给 None 而不是 0（0 会被误读成"全失败"）
        "failure_rate": round(failures / starts, 4) if starts else None,
        "unclosed": unclosed,
        "orphans": orphans,
        "failed_calls": failed,
        # 面板直接用这个渲染红/绿；有未闭合或孤儿一律不健康
        "healthy": not unclosed and not orphans,
    }


def run_audit(storage, session_id, timing_records=None):
    """固定验收步（D16–D19 必跑 / §7 eval 前置门禁）：
    配对核查（A8）+ 单调断言（A9）+ 时效口径（若提供）。

    不过则本轮数据作废——时效数字标 NA，禁止用时间差推算（§6C 第5条）。
    """
    verdict = audit_session(storage, session_id)
    events = storage.list_events(session_id)
    mono_ok, bad_ids = monotonic_ok(events)
    verdict["monotonic_ok"] = mono_ok
    verdict["bad_elapsed"] = bad_ids
    if timing_records is not None:
        verdict["timing"] = {}
        for rec in timing_records:
            status, target, sec = rec.verdict()
            verdict["timing"][rec.metric] = {
                "status": status, "target_sec": target, "observed_sec": round(sec, 6)
            }
    # 门禁：配对不过 / 单调不过 → 本轮作废，时效一律 NA
    gate_ok = verdict["ok"] and mono_ok
    verdict["gate_ok"] = gate_ok
    if not gate_ok:
        if "timing" in verdict:
            for v in verdict["timing"].values():
                v["status"] = "NA(审计未过：本轮作废)"
    return verdict
