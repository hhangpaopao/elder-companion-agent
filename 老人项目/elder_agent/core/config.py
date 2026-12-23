"""配置加载：.env 注入进程环境 + conf/config.yaml 声明式解析（照搬情报项目 deep_pro）。

机制（与情报项目一致，2026-12-01 改造）：
1. `load_dotenv()` 在导入时把 .env 注入 os.environ，全进程可见；
2. `conf/config.yaml` 用 `${oc.env:KEY,默认值}` 声明配置，local.yaml 可覆盖（不入库）；
3. `OmegaConf.to_container(resolve=True)` 一次性求值成 dict。

兼容：Config 类接口（get/mode/require）、parse_dotenv、ENV_KEYS 全部保留——173 项测试
直接构造 Config({}) 做 mock，不受 real .env 影响。真实配置只在 load_config() 时读取。
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from omegaconf import OmegaConf

# 与 .env.example 保持一致
ENV_KEYS = (
    "MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DB",
    "ES_HOST", "ES_PORT", "ES_INDEX",
    "QDRANT_HOST", "QDRANT_PORT", "QDRANT_COLLECTION", "QDRANT_VECTOR_SIZE",
    "REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD",
    "EMBEDDING_URL", "EMBEDDING_MODEL", "EMBEDDING_DIM",
    "QWEN_API_KEY", "QWEN_MODEL", "QWEN_RERANK_MODEL",
    "QWEN_BASE_URL",          # 百炼 OpenAI 兼容 endpoint，含 WorkspaceId（查证：help.aliyun.com）
    "QWEN_SMALL_MODEL",       # A-16 路由的小模型；留空则全部走主模型
    "TOKEN_SECRET",
    "TOKEN_BUDGET_DAY",       # A-05 每日 token 硬上限；0 = 关闭预算
    "MODEL_ROUTING",          # A-16 规则路由开关：1 开 / 0 关
    "SEMANTIC_CACHE",         # A-17 语义缓存开关：1 开 / 0 关
)

# 判定 real 模式的关键项：这些只要有值，就认为用户要接真云
REAL_TRIGGER_KEYS = (
    "MYSQL_HOST", "ES_HOST", "QDRANT_HOST", "EMBEDDING_URL", "QWEN_API_KEY",
)

# 路径集中在 core/config.py：包内模块挪动时，外部数据/配置位置不受影响。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT.parent / "测试数据"
_HERE = PROJECT_ROOT
CONF_DIR = PROJECT_ROOT / "conf"

# ① 导入即注入：.env → os.environ（情报项目同款，不再自写解析器）
load_dotenv(_HERE / ".env")

# ② YAML 声明式配置 + local 覆盖层（local.yaml 不入库）
_cfg = OmegaConf.load(CONF_DIR / "config.yaml")
_local = CONF_DIR / "local.yaml"
if _local.exists():
    _cfg = OmegaConf.merge(_cfg, OmegaConf.load(_local))

# ③ 扁平化映射：YAML 的嵌套结构 → Config 需要的扁平 ENV_KEYS
_FLAT_MAP = {
    "MYSQL_HOST": ("mysql", "host"), "MYSQL_PORT": ("mysql", "port"),
    "MYSQL_USER": ("mysql", "user"), "MYSQL_PASSWORD": ("mysql", "password"),
    "MYSQL_DB": ("mysql", "database"),
    "ES_HOST": ("es", "host"), "ES_PORT": ("es", "port"), "ES_INDEX": ("es", "index"),
    "QDRANT_HOST": ("qdrant", "host"), "QDRANT_PORT": ("qdrant", "port"),
    "QDRANT_COLLECTION": ("qdrant", "collection"),
    "QDRANT_VECTOR_SIZE": ("qdrant", "vector_size"),
    "REDIS_HOST": ("redis", "host"), "REDIS_PORT": ("redis", "port"),
    "REDIS_PASSWORD": ("redis", "password"),
    "EMBEDDING_URL": ("embedding", "url"), "EMBEDDING_MODEL": ("embedding", "model"),
    "EMBEDDING_DIM": ("embedding", "dim"),
    "QWEN_API_KEY": ("qwen", "api_key"), "QWEN_BASE_URL": ("qwen", "base_url"),
    "QWEN_MODEL": ("qwen", "model"), "QWEN_RERANK_MODEL": ("qwen", "rerank_model"),
    "QWEN_SMALL_MODEL": ("qwen", "small_model"),
    "TOKEN_SECRET": ("auth", "token_secret"),
    # 不加进 _FLAT_MAP 的后果是：.env 里填了也读不到（Config.get 永远拿默认值）。
    # TOKEN_BUDGET_DAY 之前就是这个坑，这里一并补齐。
    "TOKEN_BUDGET_DAY": ("budget", "day"),
    "MODEL_ROUTING": ("features", "model_routing"),
    "SEMANTIC_CACHE": ("features", "semantic_cache"),
}


def parse_dotenv(text):
    """兼容旧接口：解析 .env 文本为 dict（保留给测试；真实加载走 load_dotenv）。"""
    out = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        idx = value.find(" #")
        if idx >= 0:
            value = value[:idx].rstrip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in ENV_KEYS:
            out[key] = value
    return out


class Config:
    def __init__(self, values):
        self._values = {key: values.get(key, "") for key in ENV_KEYS}

    def get(self, key, default=""):
        """未定义或空值返回 default，方便填了就用、没填走默认。"""
        value = self._values.get(key, "")
        return default if value == "" else value

    @property
    def mode(self):
        """关键连接项全空 = mock；任一非空 = real。"""
        return "real" if any(self._values.get(k) for k in REAL_TRIGGER_KEYS) else "mock"

    def require(self, key):
        """real 模式取必填项；缺失时明确报错，不静默降级。"""
        value = self._values.get(key, "")
        if not value:
            raise RuntimeError(
                "real 模式缺少必填配置 %s；请在 .env 中填写，或清空全部连接项走 mock 模式" % key
            )
        return value


def load_config(env_path=None, use_yaml=True):
    """加载配置。默认从 conf/config.yaml（值来自 os.environ，已由 load_dotenv 注入）。

    - use_yaml=False 或 env_path 指定 → 走旧 .env 直读路径（测试/隔离用）；
    - 默认 → YAML resolve，返回真实配置（含 .env 里的真云地址）。
    """
    if not use_yaml or env_path:
        path = Path(env_path) if env_path else (_HERE / ".env")
        if not path.exists():
            return Config({})
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError("读取 .env 失败：%s" % exc)
        return Config(parse_dotenv(text))

    resolved = OmegaConf.to_container(_cfg, resolve=True)
    values = {}
    for key, (section, field) in _FLAT_MAP.items():
        values[key] = str(resolved.get(section, {}).get(field, "") or "")
    return Config(values)
