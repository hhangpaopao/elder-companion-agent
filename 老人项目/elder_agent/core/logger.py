"""应用日志：控制台 + 按天文件，session_id 自动注入。

设计参照情报项目 deep_pro 的 logger（loguru 版），用**标准库**实现——
start.sh 用系统 python 启动，loguru 只装在别的项目的 .venv 里，不能依赖。

格式（与情报项目一致，便于交叉排查）：
    2026-12-02 20:48:04 | INFO     | session=S-xxx | server:do_POST:161 - POST /agent/chat 200

三条纪律：
1. **原始事实**：只记步骤名 / ID / 耗时 / 失败类型 / token 数，不记结论、不记对话原文。
   老人说的话可能含身份证、手机号、病史——日志落盘后不受 90 天对话清理约束，
   写进去就是永久泄露。要记内容只能记脱敏后的摘要，且必须有正当排障理由。
2. **session 自动注入**：ContextVar 在每个请求入口 set、出口 reset；
   并发请求各线程独立（ThreadingHTTPServer），不会串台。
3. **降级要喊出来**：业务侧降级统一用 `log.warning`（每次都记，不受 warnings 的位置级去重影响）；
   仍保留 captureWarnings 兜底第三方库的 warnings，不让降级只飘在终端上。

level 由 LOG_LEVEL 覆盖（非法值回退 INFO），不改代码就能临时调级。
"""

import logging
import logging.handlers
import os
import re
import warnings
from contextvars import ContextVar
from pathlib import Path

# 路径集中放这里，避免 core.config 导入链和 logger 互相绕
PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = PROJECT_ROOT / "logs"

_LEVELS = {"TRACE": 5, "DEBUG": 10, "INFO": 20, "SUCCESS": 25,
           "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

_session_var = ContextVar("elder_agent_session", default="-")


def set_session(session_id):
    """请求入口调用；返回 token，出口必须 reset_session(token)。

    白名单校验（照搬情报项目 core/context.py）：不合法整个丢弃，不做字符替换。
    替换会留下可冒充日志内容的残留词（如把换行换成下划线后 f|ake 仍在行里）；
    丢弃才是干净的——日志里只会出现合法 ID 或 "-"。
    """
    candidate = str(session_id or "")[:64]
    safe = candidate if re.fullmatch(r"[0-9A-Za-z_-]{1,64}", candidate) else "-"
    return _session_var.set(safe)


def reset_session(token):
    try:
        _session_var.reset(token)
    except (ValueError, RuntimeError):
        pass        # 清理阶段不抛错，掩盖主流程异常是大忌


class _SessionFilter(logging.Filter):
    def filter(self, record):
        record.session_id = _session_var.get()
        return True


_FORMAT = ("%(asctime)s | %(levelname)-8s | session=%(session_id)s | "
           "%(module)s:%(funcName)s:%(lineno)d - %(message)s")
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup(base_dir=None, level=None):
    """幂等初始化。服务启动时调用一次；测试可用 base_dir 指向临时目录。"""
    global _configured
    if _configured:
        return logging.getLogger("elder_agent")

    root = logging.getLogger()
    raw = str(level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    num = _LEVELS.get(raw, logging.INFO)
    root.setLevel(num)

    fmt = logging.Formatter(_FORMAT, datefmt=_DATEFMT)
    sess = _SessionFilter()

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.addFilter(sess)
    root.addHandler(console)

    log_dir = Path(base_dir) if base_dir else LOG_DIR
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        # 按天轮转，保留 14 天——和情报项目一致；UTF-8 保证中文可读
        fh = logging.handlers.TimedRotatingFileHandler(
            log_dir / "app.log", when="midnight", interval=1,
            backupCount=14, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.addFilter(sess)
        root.addHandler(fh)
    except OSError as exc:
        # 日志写不了不能拖垮服务：控制台照常，落盘失败如实报
        warnings.warn("日志文件不可用（%s），本次只输出到控制台" % exc)

    # 兜底：第三方库/遗留代码的 warnings.warn 也归集进日志。
    # 业务侧降级已改为 log.warning，不受 warnings 默认的位置级去重影响（每次都记）。
    logging.captureWarnings(True)
    py_warnings = logging.getLogger("py.warnings")
    py_warnings.setLevel(num)
    # py.warnings 没有自己的 handler → propagate 到 root 的两个 handler

    _configured = True
    logging.getLogger("elder_agent").info(
        "日志初始化完成：level=%s, dir=%s", raw, log_dir)
    return logging.getLogger("elder_agent")


def reset_for_test():
    """仅测试用：拆掉 handler、复位 session，让下一个用例从干净状态开始。"""
    global _configured
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    _configured = False
    logging.captureWarnings(False)
    _session_var.set("-")
