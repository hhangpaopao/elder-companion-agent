"""连接健康检查（D2 末"五项逐个验通"的落地）。

用法（在 Agent2 目录）：python -m 老人项目.health_check
或直接（在 老人项目 目录）：python health_check.py

行为纪律：
- env 全空 → 报 MOCK 模式，逐项标"跳过（未配置）"，退出码 0，不假装验通；
- env 填了 → 逐项真连，成功 PASS、失败 FAIL 并给原因，任一 FAIL 退出码 1；
- 【DEGRADED】适配器按设计允许静默降级（当前仅 Redis）且健康检查返回不可用时，
  标 DEGRADED：如实标注、不阻塞主流程（退出码 0），但**绝不算 PASS、绝不说"全部 PASS"**；
- 【待校准常量】未填 → 相应项报 UNCALIBRATED，退出码 1，明确"连得上但未校准"，不算通过；
- 不测模型能力 / 不测向量质量（无金标，C 档不主张），只测连通与配置完整性。
"""

import sys

from elder_agent.core.config import load_config
import elder_agent.adapters.real_adapters as ra

# 状态语义（防误读）：
#   PASS         连通且健康
#   FAIL         连接失败 / 健康检查返回不可用且未声明可降级 / 返回值违约
#   UNCALIBRATED 连得上但关键常量未校准
#   DEGRADED     按设计静默降级（已 warning），不阻塞但**不算 PASS**
#   SKIP         mock 模式未配置，未验
STATUSES = ("PASS", "FAIL", "UNCALIBRATED", "DEGRADED", "SKIP")


def probe(cfg, name, factory, results):
    """探测单项健康度，结果追加 (name, status, detail) 到 results。

    关键（原先的 bug）：health_check() 的返回值必须检查——
    RedisCache 按设计连不上时返回 False（并 warning 降级），
    忽略返回值就会把"连不上"错记成 PASS（假装验通，违反探活纪律）。
    """
    from elder_agent.adapters.adapters import AdapterError
    try:
        adapter = factory(cfg)
        healthy = adapter.health_check() if hasattr(adapter, "health_check") else True
    except AdapterError as exc:
        msg = str(exc)
        status = "UNCALIBRATED" if "未校准" in msg else "FAIL"
        results.append((name, status, msg))
        return

    if healthy is True:
        results.append((name, "PASS", "连通且配置完整"))
    elif healthy is False:
        # 只有显式声明 DEGRADE_OK 的适配器（当前仅 Redis）才算降级，其余一律 FAIL：
        # 绝不允许"返回不可用却被当成通过"。
        if getattr(adapter, "DEGRADE_OK", False):
            results.append((name, "DEGRADED",
                            "连接不可用，按设计静默降级、不阻塞主流程（已 warning 留痕）；不算 PASS"))
        else:
            results.append((name, "FAIL",
                            "健康检查返回不可用，且未声明允许降级（不冒充 PASS）"))
    else:
        results.append((name, "FAIL",
                        "health_check 返回值类型为 %s，非布尔违反接口契约" % type(healthy).__name__))


def check_all(cfg):
    """返回 (模式, [(服务, 状态, 说明), ...])。状态见 STATUSES。"""
    if cfg.mode == "mock":
        return "mock", [
            (name, "SKIP", "未配置连接项（mock 模式，不假装验通）")
            for name in ("MySQL", "Elasticsearch", "Qdrant", "Redis", "embedding:8081", "千问")
        ]

    results = []
    probe(cfg, "MySQL", ra.MySQLStorage, results)
    probe(cfg, "Elasticsearch", ra.ESSearch, results)
    probe(cfg, "Qdrant", ra.QdrantVector, results)
    probe(cfg, "Redis", ra.RedisCache, results)
    probe(cfg, "embedding:8081", ra.HTTPEmbedding, results)
    probe(cfg, "千问", ra.QwenLLM, results)
    return "real", results


def main():
    cfg = load_config()
    mode, results = check_all(cfg)
    print("模式：%s" % mode)
    print("-" * 60)
    for name, status, detail in results:
        print("[%-12s] %-16s %s" % (status, name, detail))
    print("-" * 60)
    bad = [r for r in results if r[1] in ("FAIL", "UNCALIBRATED")]
    degraded = [r for r in results if r[1] == "DEGRADED"]
    if mode == "mock":
        print("结论：mock 模式，未验任何真实连接。填 .env 后重跑。")
        return 0
    if bad:
        print("结论：%d 项未通过（FAIL/UNCALIBRATED），不算验通。" % len(bad))
        return 1
    if degraded:
        print("结论：%d 项 PASS、%d 项 DEGRADED（静默降级，不阻塞主流程）；"
              "无 FAIL，但不是全部 PASS。" % (len(results) - len(degraded), len(degraded)))
        return 0
    print("结论：六项全部 PASS（仅连通性与配置完整性，不主张模型/向量效果）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
