"""护理任务候选：把当天信号按确定性规则映射成"值得人工/护理跟进"的候选。

为什么判据在 Python 而不是 Java：
「哪条信号该变成护理任务」和 proactive 的「该不该发关怀」是同一类业务判据，
只放一份在这里；Java 只负责落 care_task、推状态机（J-02/J-03 分工），
两侧不各判一遍，才不会出现"Java 认为该建、Python 认为不该建"的两套口径。

边界（与 signals.py 一致，不越界）：
- 只回答"这条信号值不值得跟进"，不诊断、不打分、不下疾病结论；
- 每条候选带 signal_ids 与原文锚点，可逐条回溯到老人原话；
- 同一老人同一天同一 kind 只出一条（聚合），避免同类刷屏；
- 没有信号就返回空列表——不编造"可能有风险"的占位任务。

**危险话术不建任务**（`handled_by="alert"`）：它已有独立的预警通道 + 两步确认
（`alert` 表 / `/agent/alerts/resolve`）。再建一条 urgent 任务就是两套待办互相打架——
预警处理完了任务还挂着 pending，任务关了预警还在。所以这里只做标注，让核查人
知道"这件事走预警那条线"，不新增待办。
"""

# 信号类型 → (kind, 基础严重度, 任务标题, 是否落成任务, 由谁处理)
# 顺序即优先级：urgent 必须排在 comfort / visit / followup 之前。
_KIND_BY_TYPE = {
    "危险话术": ("urgent", "high", "对话出现危险表达，已转预警通道", False, "alert"),
    "心情倾向": ("comfort", "medium", "出现负向情绪表达，建议主动关怀", True, ""),
    "孤独想念": ("visit", "low", "表达想念或孤独，建议联系家属或安排探视", True, ""),
    "语言细节": ("followup", "low", "出现重复讲述或遗忘迹象，建议关注", True, ""),
}
_KIND_ORDER = ("urgent", "medication", "comfort", "visit", "followup")
_KIND_LABEL = {
    "urgent": "危险话术",
    "medication": "用药遗漏",
    "comfort": "负向情绪",
    "visit": "孤独想念",
    "followup": "语言细节",
}

# 「语言细节」里凡是锚点落在用药上的，改判成用药待办：
# 同样一条信号，护理员看到"忘了吃药"该去提醒服药，看到"话到嘴边"才该关注认知。
# 判据是锚点原文里的字，不是模型判断——可断言、可复算。
_MEDICATION_ANCHOR_KEY = "药"
_MEDICATION_RULE = ("medication", "medium", "出现用药遗漏迹象，建议提醒服药", True, "")


def _attr(obj, name, default=""):
    """信号可能是 dataclass 也可能是 dict（Java 侧回传/测试夹具都用得上）。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def build_candidates(elder_id, signals, date):
    """把某位老人**当天**的信号聚合成护理任务候选。

    :param signals: Signal 对象或 dict 的可迭代；只取 source_time 以 date 开头的
    :param date: yyyy-MM-dd
    :return: 按 urgent → comfort → visit → followup 排序的候选列表
    """
    buckets = {}
    for s in signals or []:
        source_time = _attr(s, "source_time") or ""
        if not source_time.startswith(date):
            continue            # 历史信号不能混进今天的任务：那是旧事重提
        stype = _attr(s, "signal_type")
        content = _attr(s, "content") or ""
        # 正向情绪不生成任务：陪伴不是每句好话都要跟进，否则任务列表失去信噪比
        if stype == "心情倾向" and "负向" not in content:
            continue
        rule = _KIND_BY_TYPE.get(stype)
        if not rule:
            continue
        kind, severity, title, creates, handled_by = rule
        if kind == "followup" and _MEDICATION_ANCHOR_KEY in (_attr(s, "source_anchor") or ""):
            kind, severity, title, creates, handled_by = _MEDICATION_RULE
        b = buckets.setdefault(kind, {
            "kind": kind, "severity": severity, "title": title,
            "creates": creates, "handled_by": handled_by,
            "signal_ids": [], "anchors": [], "times": [],
        })
        signal_id = _attr(s, "signal_id")
        if signal_id:
            b["signal_ids"].append(signal_id)
        anchor = _attr(s, "source_anchor")
        if anchor and anchor not in b["anchors"] and len(b["anchors"]) < 3:
            b["anchors"].append(anchor)     # 最多留 3 条锚点，够核查人回溯又不刷屏
        b["times"].append(source_time)

    out = []
    for kind in _KIND_ORDER:
        b = buckets.get(kind)
        if not b:
            continue
        count = len(b["signal_ids"])
        severity = b["severity"]
        # 单条负向表达是常态，两条以上才升 medium：条数是可断言的事实，不是模型打分
        if kind == "comfort" and count < 2:
            severity = "low"
        out.append({
            "candidate_id": "CARE-%s-%s-%s" % (elder_id, kind, date),
            "elder_id": elder_id,
            "kind": kind,
            "severity": severity,
            "title": b["title"],
            "reason": "当天命中 %d 条%s信号" % (count, _KIND_LABEL.get(kind, kind)),
            "signal_ids": b["signal_ids"],
            "anchors": b["anchors"],
            "source_time": max(b["times"]) if b["times"] else "",
            "date": date,
            # 落不落成 care_task 由这里定：urgent 走预警通道，不重复建待办
            "create_task": b["creates"],
            "handled_by": b["handled_by"],
        })
    return out
