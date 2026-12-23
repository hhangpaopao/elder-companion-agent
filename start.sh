#!/usr/bin/env bash
# 双栈一键启动：从 老人项目/.env 读取共享密钥并 export，保证 Java(8080) 与 Python(8100) 鉴权对齐。
# 用法：
#   ./start.sh            # 起 Python 8100 + Java 8080（前台，Ctrl-C 一起停）
#   ./start.sh python     # 只起 Python 内核
#   ./start.sh java       # 只起 Java 业务（需 Python 已在跑）
#   ./start.sh check      # 只校验配置与编译，不启动任何服务
#   ./start.sh compile    # 只编译 Java（与 start.ps1 compile 等价）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$ROOT/老人项目/.env"
PY_DIR="$ROOT/老人项目"
JAVA_DIR="$ROOT/backend-java"

# 从 .env 读 KEY=VALUE（忽略 # 注释与空行，去掉行尾 CR 与引号）
read_env() {
  local key="$1"
  [ -f "$ENV_FILE" ] || { echo "✗ 缺少 $ENV_FILE" >&2; return 1; }
  local line
  line=$(grep -E "^${key}=" "$ENV_FILE" | head -1 || true)
  [ -n "$line" ] || { echo "✗ .env 缺少 $key" >&2; return 1; }
  local value="${line#*=}"
  value="${value%$'\r'}"                       # 去 Windows 换行
  value="${value%\"}" ; value="${value#\"}"    # 去双引号
  value="${value%\'}" ; value="${value#\'}"    # 去单引号
  printf '%s' "$value"
}

TOKEN_SECRET=$(read_env TOKEN_SECRET)
AGENT_KEY=$(read_env AGENT_KEY)
AGENT_URL=$(read_env AGENT_URL)

# fail-fast：密钥不能是占位/dev 值，否则双栈会用默认密钥裸奔
case "$TOKEN_SECRET" in
  ""|dev-only-secret*) echo "✗ TOKEN_SECRET 未配置真实值" >&2; exit 1 ;;
esac
case "$AGENT_KEY" in
  ""|dev-agent-key*) echo "✗ AGENT_KEY 未配置真实值" >&2; exit 1 ;;
esac
[ -n "$AGENT_URL" ] || { echo "✗ AGENT_URL 为空" >&2; exit 1; }

export TOKEN_SECRET AGENT_KEY AGENT_URL
echo "✓ 已从 .env 载入 TOKEN_SECRET / AGENT_KEY / AGENT_URL（值不回显）"
echo "  AGENT_URL=$AGENT_URL"
echo "  Python 验签密钥 AGENT_KEY 与 Java agent.key 已对齐（同一值）"

PY_PID=""
cleanup() {
  if [ -n "$PY_PID" ] && kill -0 "$PY_PID" 2>/dev/null; then
    echo "停止 Python 内核 (pid $PY_PID)…"
    kill "$PY_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

start_python() {
  echo "启动 Python Agent 内核：http://127.0.0.1:8100"
  (cd "$PY_DIR" && exec python -m elder_agent.api.server --port 8100) &
  PY_PID=$!
}

start_java() {
  echo "编译并启动 Java 业务服务：http://127.0.0.1:8080"
  cd "$JAVA_DIR" && exec ./build.sh
}

MODE="${1:-all}"
case "$MODE" in
  compile)
    # 与 start.ps1 compile 对齐：只编译，不跑测试、不启动服务
    (cd "$JAVA_DIR" && ./build.sh compile)
    ;;
  check)
    echo "校验模式：不启动服务"
    (cd "$PY_DIR" && python -m unittest discover -s tests -t . -q 2>&1 | tail -3)
    (cd "$JAVA_DIR" && ./build.sh compile 2>&1 | tail -2)
    ;;
  python)
    start_python
    wait "$PY_PID"
    ;;
  java)
    start_java
    ;;
  all)
    start_python
    sleep 2
    if ! kill -0 "$PY_PID" 2>/dev/null; then
      echo "✗ Python 内核启动失败，停止" >&2
      exit 1
    fi
    start_java
    ;;
  *)
    echo "用法：./start.sh [compile|all|python|java|check]" >&2
    exit 2
    ;;
esac
