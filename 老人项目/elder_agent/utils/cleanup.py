"""90 天清理：只删 turn 表（对话原文），默认 dry-run。

为什么只删 turn（对应 schema.sql 的隐私纪律）：
- turn 是唯一逐字原文表，是隐私风险的载体；signal/memory/event/alert/checkpoint
  都是已提炼的证据或审计真相源，删了等于毁证据，一律不碰。
- 保留期 90 天：created_at 早于 cutoff 的行才清理；created_at 为空（时间未知）
  不删——宁可留着，不臆造"过期"。

三条纪律（写死，不靠自觉）：
1. **默认只读**：不加 --execute 只报"会删几行"，绝不写；真删必须显式 --execute；
2. **不在启动时跑**：这是独立 CLI，服务启动流程不引用本模块，不会静默删数据；
3. **只报数量**：输出只给行数，不打印任何 turn.text（原文不进终端/日志）。

用法（在 老人项目 目录）：
    python -m elder_agent.utils.cleanup                       # dry-run：报会删几行
    python -m elder_agent.utils.cleanup --execute             # 真删
    python -m elder_agent.utils.cleanup --execute --elder-id E001  # 只删某老人
    python -m elder_agent.utils.cleanup --days 30             # 自定义保留天数
    python -m elder_agent.utils.cleanup --now 2026-12-02T23:00:00  # 测试锚点
    python -m elder_agent.utils.cleanup --json                # 机器读

退出码：0 正常（dry-run 或删除成功）/ 3 非 real 模式（无持久化数据，不造假）
        / 4 存储操作失败。
"""

import argparse
import json
import sys
from datetime import datetime, timedelta

DEFAULT_DAYS = 90
CREATED_FMT = "%Y-%m-%dT%H:%M:%S"   # 与 demo_service._now_iso() 同格式，ISO 字符串可直接比


def cutoff_of(now, days=DEFAULT_DAYS):
    """cutoff = now - days 天，格式化成与 turn.created_at 同构的字符串。

    created_at 是 '%Y-%m-%dT%H:%M:%S' 定宽字符串，字典序 == 时间序，可直接比。
    """
    return (now - timedelta(days=days)).strftime(CREATED_FMT)


def _parse_now(value):
    if value:
        return datetime.strptime(value, CREATED_FMT)
    return datetime.now()


def plan(storage, cutoff, elder_id=None):
    """只数不删：返回待清理行数。dry-run 路径只走这里。"""
    return storage.count_turns_before(cutoff, elder_id)


def run(storage, cutoff, elder_id=None, execute=False):
    """清理入口。返回 dict；execute=False 时 only 计划，不写。

    先 count 再（可选）delete：删除后立即再 count 一次，确认真的降到 0——
    不用"delete 没报错"冒充"删干净了"。
    """
    before = storage.count_turns_before(cutoff, elder_id)
    result = {
        "cutoff": cutoff,
        "elder_id": elder_id or "(all)",
        "mode": "execute" if execute else "dry-run",
        "would_delete": before,
    }
    if not execute:
        result["deleted"] = 0
        result["remaining"] = before
        return result

    deleted = storage.delete_turns_before(cutoff, elder_id)
    remaining = storage.count_turns_before(cutoff, elder_id)
    result["deleted"] = deleted
    result["remaining"] = remaining
    # 删了却没删干净：明确报警，不冒充成功
    result["ok"] = (remaining == 0)
    return result


def _open_storage():
    """按真实配置打开存储；mock 模式无持久化数据，明确拒绝（复用 replay 口径）。"""
    import elder_agent.adapters.adapters as adapters
    from elder_agent.core.config import load_config

    cfg = load_config()
    if cfg.mode != "real":
        return None, cfg
    return adapters.get_adapter("storage", cfg), cfg


def main(argv=None):
    parser = argparse.ArgumentParser(description="90 天清理：只删 turn 表，默认 dry-run")
    parser.add_argument("--execute", action="store_true", help="真删；不加只报会删几行")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="保留天数（默认 90）")
    parser.add_argument("--elder-id", default=None, help="只清指定老人（默认全部）")
    parser.add_argument("--now", default=None, help="测试锚点：指定当前时间（ISO，秒）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（默认人读版）")
    args = parser.parse_args(argv)

    if args.days < 1:
        print("--days 必须为正整数", file=sys.stderr)
        return 4

    try:
        now = _parse_now(args.now)
    except ValueError:
        print("--now 格式须为 %s（例 2026-12-02T23:00:00）" % CREATED_FMT, file=sys.stderr)
        return 4

    storage, cfg = _open_storage()
    if storage is None:
        print("当前 mode=%s：对话原文只在进程内存，新进程读不到，无可清理数据。" % cfg.mode,
              file=sys.stderr)
        print("90 天清理需要 real 模式（MySQL）；本次不造假、不删任何东西。", file=sys.stderr)
        return 3

    cutoff = cutoff_of(now, args.days)
    try:
        result = run(storage, cutoff, args.elder_id, args.execute)
    except Exception as exc:
        print("清理失败：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 4
    finally:
        close = getattr(storage, "close", None)
        if callable(close):
            close()

    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.execute:
        print("已删除 %d 行 ｜ 剩余待清理 %d 行 ｜ cutoff=%s ｜ 老人=%s"
              % (result["deleted"], result["remaining"], result["cutoff"], result["elder_id"]))
        if not result.get("ok"):
            print("[警告] 删后仍有早于 cutoff 的行，请复查", file=sys.stderr)
    else:
        print("dry-run：将删除 %d 行 ｜ cutoff=%s ｜ 老人=%s（未删任何数据；真删加 --execute）"
              % (result["would_delete"], result["cutoff"], result["elder_id"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
