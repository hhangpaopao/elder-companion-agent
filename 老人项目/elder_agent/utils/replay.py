"""只读回放器：把一次会话的 event + checkpoint 还原成可读时间线。

为什么需要（对应 / 亲自踩过的痛点）：
- 线上出问题的不是"答案不好看"，而是"它怎么走到这个答案"；
- 现有 event 表 + checkpoint 已经记了每一步的原始事实，但只能"续跑"，不能"复盘"；
- 这里做播放式回放（Effective AI Agent 三层里的第一层）：不重跑模型、不重打工具，
  只按当时记下的 start/end/cancel/usage 复现现场，定位责任步骤。

三条纪律（写死，不靠自觉）：
1. **只读**：所有写方法经 ReadOnlyStorage 直接抛 PermissionError；回放不可能改数据；
2. **不补不猜**：缺 start、缺闭合、缺 checkpoint 都如实标 missing/unpaired，
   不推断"应该是什么"、不补造 span；
3. **不冒充时序**：event 表没有时间列，顺序按**步骤语义**（gate→danger_gate→retrieve→generate→done）
   重建，同一事件流内的先后由记录顺序决定；文本输出里明确标注这一点。

用法（在 老人项目 目录）：
    python -m elder_agent.utils.replay --session-id sess-E001-xxxx
    python -m elder_agent.utils.replay --session-id sess-E001-xxxx --json

边界：
- mock 模式的 event 只活在进程内存里，新进程读不到 → 明确报"无持久化数据"，不造假；
- 回放不等于回归：想比较"改 prompt 前后"，需要另做半确定回放（冻结检索只重跑模型），
  本模块不做，避免一上来就引入模型调用。
"""

import argparse
import json
import sys

# 步骤语义顺序：用于在没有时间列时重建执行先后（retrieve 在 generate 内部先发生）
STEP_ORDER = ("gate", "danger_gate", "retrieve", "generate", "done")

# 只读白名单之外的写方法：显式列出，避免用前缀误伤 close() 这类收尾操作
WRITE_METHODS = frozenset({
    "save_memory", "save_checkpoint", "save_events", "save_alert",
    "close_memory_version", "resolve_alert",
})

MAX_TEXT_PREVIEW = 200


class ReadOnlyStorage:
    """存储的只读视图：写方法一律抛错，读方法原样转发。

    包装而不是复制，保证回放看到的就是库里那份数据；也不依赖调用方自觉不写。
    """

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name in WRITE_METHODS:
            raise PermissionError("回放为只读：禁止调用 %s" % name)
        return getattr(self._inner, name)


def _step_index(name):
    """步骤名（如 loop.gate / retrieve.hybrid）→ 语义序号；未知步骤排最后。

    按点分段逐段匹配，不能只取最后一段：retrieve.hybrid 的尾段是 hybrid，
    会落到"未知步骤"，把检索排到生成后面。
    """
    for token in (name or "").split("."):
        if token in STEP_ORDER:
            return STEP_ORDER.index(token)
    return len(STEP_ORDER)


def _group_events(events):
    """按 tool_call_id 分组，保留记录顺序作为同步骤内的稳定次序。"""
    groups = {}
    for idx, ev in enumerate(events):
        group = groups.setdefault(ev.tool_call_id, {"first": idx, "events": []})
        group["events"].append(ev)
    return groups


def _elapsed_ms(group):
    """耗时取闭包事件里的 elapsed_ns；没有就不给数字（不估）。"""
    for ev in group["events"]:
        if ev.kind in ("end", "cancel", "error") and isinstance(ev.elapsed_ns, int):
            return round(ev.elapsed_ns / 1e6, 3)
    return None


def _name_of(group):
    for ev in group["events"]:
        detail = ev.detail or ""
        if detail:
            return detail.split(" | ")[0].strip()
    return "unknown"


def _detail_of(group):
    """优先取闭合事件的 detail：失败原因在 cancel/error 上，start 只有入参。"""
    for kind in ("error", "cancel", "end", "start"):
        for ev in group["events"]:
            if ev.kind == kind and ev.detail:
                return ev.detail
    return ""


def _start_detail_of(group):
    for ev in group["events"]:
        if ev.kind == "start" and ev.detail:
            return ev.detail
    return ""


def _usage_of(group):
    usage = {}
    for ev in group["events"]:
        if ev.kind != "usage":
            continue
        if ev.prompt_tokens is not None:
            usage["prompt_tokens"] = int(ev.prompt_tokens)
        if ev.completion_tokens is not None:
            usage["completion_tokens"] = int(ev.completion_tokens)
        if not usage:
            usage["note"] = "usage 事件未带 token 字段，仅保留 detail"
    return usage


def _status_of(group):
    kinds = {ev.kind for ev in group["events"]}
    if "cancel" in kinds:
        return "cancel"
    if "error" in kinds:
        return "error"
    if "end" in kinds:
        return "end"
    return "unclosed"          # 只有 start：进程被杀/未走到 finally，如实标未闭合


def _output_of(group, checkpoint_map):
    """优先取 checkpoint 里记的产出；没有就只给闭合 detail（不猜）。"""
    call_id = group["events"][0].tool_call_id
    cp = checkpoint_map.get(call_id)
    if cp is not None:
        return cp.state or {}
    for ev in group["events"]:
        if ev.kind in ("end", "cancel", "error") and ev.detail:
            return {"detail": ev.detail}
    return {}


def build_timeline(storage, session_id):
    """构造一次会话的回放时间线（纯读）。

    返回 dict；status: ok / not_found。
    not_found 是明确结果（没有数据），不是异常，更不是"回放成功但空列表"。
    """
    ro = storage if isinstance(storage, ReadOnlyStorage) else ReadOnlyStorage(storage)
    events = list(ro.list_events(session_id) or [])
    checkpoints = list(ro.load_checkpoints(session_id) or [])

    if not events and not checkpoints:
        return {
            "status": "not_found",
            "session_id": session_id,
            "read_only": True,
            "note": "该会话在 event 与 checkpoint 中均无记录；不返回空时间线冒充回放成功",
            "steps": [],
            "warnings": [],
        }

    checkpoint_map = {cp.tool_call_id: cp for cp in checkpoints}
    groups = _group_events(events)
    warnings = []
    has_seq = bool(events) and all(ev.seq is not None for ev in events)

    ordered = sorted(groups.values(), key=lambda g: (_step_index(_name_of(g)), g["first"]))
    steps = []
    for seq, group in enumerate(ordered, start=1):
        name = _name_of(group)
        kinds = {ev.kind for ev in group["events"]}
        usage = _usage_of(group)
        if "start" not in kinds:
            warnings.append("%s 缺 start（只见到 %s）：配对不成立，可能被截断或 event_id 冲突丢行"
                            % (name, "/".join(sorted(kinds))))
        if "start" in kinds and not ({"end", "cancel", "error"} & kinds):
            warnings.append("%s 只有 start、未闭合：进程可能被中断，未补 cancel" % name)
        steps.append({
            "seq": seq,
            "name": name,
            "call_id": group["events"][0].tool_call_id,
            "status": _status_of(group),
            "paired": "start" in kinds and bool({"end", "cancel", "error"} & kinds),
            "elapsed_ms": _elapsed_ms(group),
            "detail": _detail_of(group),
            "start_detail": _start_detail_of(group),
            "usage": usage,
            "output": _output_of(group, checkpoint_map),
        })

    # checkpoint 有记录、event 却没有对应 call_id：多为断点续跑时该步被幂等跳过
    event_calls = set(groups)
    skipped = [
        {"step": cp.step, "call_id": cp.tool_call_id, "note": "checkpoint 有记录，event 无对应（可能被幂等跳过）"}
        for cp in checkpoints if cp.tool_call_id not in event_calls
    ]

    # 配对核查复用现有口径：start 数 == end + cancel；usage 不参与
    from elder_agent.security.events import pairing_ok
    ok, bad_call, counts = pairing_ok(events)
    if not ok:
        warnings.append("配对核查未通过：call_id=%s 计数=%s" % (bad_call, counts))

    usage_total = {"prompt_tokens": 0, "completion_tokens": 0}
    for step in steps:
        for key in ("prompt_tokens", "completion_tokens"):
            if key in step["usage"]:
                usage_total[key] += step["usage"][key]

    return {
        "status": "ok",
        "session_id": session_id,
        "elder_id": events[0].elder_id if events else "",
        "read_only": True,
        "steps": steps,
        "checkpoint_skipped": skipped,
        "pairing": {"ok": ok, "failed_call_id": bad_call, "counts": counts},
        "usage_total": usage_total if any(usage_total.values()) else None,
        "warnings": warnings,
        "source": ("event（按 seq 写入顺序）+ checkpoint" if has_seq else
                   "event + checkpoint（无 seq，顺序按步骤语义重建，不代表物理时序）"),
    }


def render_text(timeline):
    """人读版：一行一步，警告单列；缺数据处直接写"未记录"。"""
    if timeline["status"] != "ok":
        return "回放失败：%s\n%s" % (timeline["status"], timeline.get("note", ""))

    lines = []
    pair = timeline["pairing"]
    lines.append("会话 %s ｜ 老人 %s ｜ %d 步 ｜ 配对：%s"
                 % (timeline["session_id"], timeline["elder_id"] or "-",
                    len(timeline["steps"]), "通过" if pair["ok"] else "未通过"))
    lines.append("-" * 72)
    for step in timeline["steps"]:
        elapsed = "-" if step["elapsed_ms"] is None else "%.1fms" % step["elapsed_ms"]
        line = "%d. %-18s %-8s %9s" % (step["seq"], step["name"], step["status"], elapsed)
        if step["usage"]:
            line += "  usage in=%s out=%s" % (
                step["usage"].get("prompt_tokens", "-"),
                step["usage"].get("completion_tokens", "-"))
        lines.append(line)
        detail = (step["detail"] or "").replace("\n", " ")
        if detail:
            lines.append("    %s" % detail[:MAX_TEXT_PREVIEW])
        output = step["output"]
        reply = output.get("reply") if isinstance(output, dict) else None
        if reply:
            lines.append("    → %s" % str(reply)[:MAX_TEXT_PREVIEW])
    if timeline["checkpoint_skipped"]:
        lines.append("-" * 72)
        for item in timeline["checkpoint_skipped"]:
            lines.append("跳过 %s（%s）" % (item["step"], item["note"]))
    if timeline["usage_total"]:
        lines.append("-" * 72)
        lines.append("本轮 token 合计：in=%d out=%d"
                     % (timeline["usage_total"]["prompt_tokens"],
                        timeline["usage_total"]["completion_tokens"]))
    if timeline["warnings"]:
        lines.append("-" * 72)
        for warning in timeline["warnings"]:
            lines.append("[警告] %s" % warning)
    lines.append("-" * 72)
    lines.append("数据来源：%s" % timeline["source"])
    return "\n".join(lines)


def _open_storage():
    """按真实配置打开存储；mock 模式明确指出"没有持久化数据可回放"。"""
    import elder_agent.adapters.adapters as adapters
    from elder_agent.core.config import load_config

    cfg = load_config()
    if cfg.mode != "real":
        return None, cfg
    return adapters.get_adapter("storage", cfg), cfg


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读回放：按 session_id 还原一次会话时间线")
    parser.add_argument("--session-id", required=True, help="会话 id（如 sess-E001-3f2a1b）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（默认人读版）")
    args = parser.parse_args(argv)

    storage, cfg = _open_storage()
    if storage is None:
        print("当前 mode=%s：event/checkpoint 只在进程内存，新进程读不到，无法回放。" % cfg.mode,
              file=sys.stderr)
        print("回放需要 real 模式（MySQL）；本次不造假数据。", file=sys.stderr)
        return 3

    try:
        try:
            timeline = build_timeline(storage, args.session_id)
        except Exception as exc:      # 读失败如实报，不抛栈、不冒充"回放成功"
            print("读取失败：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
            return 4
        print(json.dumps(timeline, ensure_ascii=False, indent=2, default=str)
              if args.json else render_text(timeline))
        return 0 if timeline["status"] == "ok" else 2
    finally:
        close = getattr(storage, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    sys.exit(main())
