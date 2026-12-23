"""提示词加载器：prompts/ 目录 + 按名字取用 + 变量渲染（照搬情报项目 deep_pro）。

设计要点：
1. 目录化：提示词放 prompts/{name}.md，改文案不用碰代码；
2. 按名字取：load_prompt("chat") 自动尝试 .md/.prompt/.txt，找不到时列可用名；
3. 渲染用 string.Template 而非 str.format——提示词里有 JSON 花括号/SQL 占位，
   .format() 会当变量抛 KeyError；Template 只认 ${var}，单个花括号原样保留；
4. 原文 lru_cache，渲染每次现算；reload_prompts() 清缓存，本地改完立即生效。
"""
import hashlib
from functools import lru_cache
from pathlib import Path
from string import Template

from elder_agent.core.config import PROJECT_ROOT

PROMPT_DIR = PROJECT_ROOT / "prompts"

# 短名 → 实际文件名。加新提示词时在这里登记一行（不登记也能用全称）。
ALIASES = {
    "chat": "chat_with_memory",
    "demo_reply": "demo_llm_reply",
    "banner": "demo_banner",
    "budget_fallback": "budget_fallback",
    "output_guard_fallback": "output_guard_fallback",
}

_SUFFIXES = (".md", ".prompt", ".txt")


def _resolve(name):
    """把 name/别名解析成真实文件路径；找不到时抛带候选清单的错误。"""
    stem = ALIASES.get(name, name)
    stem_path = PROMPT_DIR / stem
    if stem_path.suffix in _SUFFIXES and stem_path.is_file():
        return stem_path
    for suffix in _SUFFIXES:
        candidate = PROMPT_DIR / ("%s%s" % (stem, suffix))
        if candidate.is_file():
            return candidate
    available = ", ".join(list_prompts()) or "（目录为空）"
    raise FileNotFoundError("提示词不存在：%s（解析为 %s），可用：%s" % (name, stem, available))


@lru_cache(maxsize=None)
def _read(path_str):
    return Path(path_str).read_text(encoding="utf-8").strip() + "\n"


def list_prompts():
    """列出 prompts/ 下所有可用名字（不含后缀），便于排错。"""
    if not PROMPT_DIR.is_dir():
        return []
    return sorted(p.stem for p in PROMPT_DIR.iterdir() if p.suffix in _SUFFIXES)


def load_prompt(name, **kwargs):
    """按名字加载并渲染 ${var} 占位符；缺变量明确报错，不把 ${} 原样交给模型。"""
    raw = _read(str(_resolve(name)))
    if not kwargs:
        missing = sorted(Template(raw).get_identifiers())
        if missing:
            raise KeyError("提示词 %s 需要变量 %s，但调用时未提供" % (name, missing))
        return raw
    try:
        return Template(raw).substitute(**kwargs)
    except KeyError as exc:
        raise KeyError("提示词 %s 渲染缺少变量 %s；已提供：%s" % (
            name, exc, sorted(kwargs))) from exc
    except ValueError as exc:
        raise ValueError("提示词 %s 存在非法的 $ 占位符（如需字面量请写 $$）：%s" % (
            name, exc)) from exc


@lru_cache(maxsize=None)
def prompt_fingerprint(name):
    """提示词原文短指纹（sha256 前 8 位）：用于事件/检查点里标注是哪版文案。

    只指纹原文模板，不指纹渲染结果——渲染含用户原话，既敏感又每次都变。
    文件读不到时照常抛错（提示词是代码资产，不能假装有个假版本号）。
    """
    raw = _read(str(_resolve(name)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def reload_prompts():
    """清空原文与指纹缓存（本地调试改完 md 立即生效，无需重启）。"""
    _read.cache_clear()
    prompt_fingerprint.cache_clear()
