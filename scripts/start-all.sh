#!/usr/bin/env bash
# CodeHive 一键启动：Postgres（可选 Docker）+ 后端（uvicorn）+ 前端（Vite）。
#
# 用法：
#   bash scripts/start-all.sh                # 缺依赖时自动安装，启动并打开浏览器
#   bash scripts/start-all.sh --no-open      # 不自动打开浏览器
#   bash scripts/start-all.sh --install      # 强制 uv sync + npm install
#   bash scripts/start-all.sh --no-docker    # 使用已有数据库，不启动 compose
#
# 端口可用环境变量覆盖：
#   BACKEND_PORT=8001 FRONTEND_PORT=5174 bash scripts/start-all.sh
#
# Ctrl+C 会停止本次脚本启动的后端与前端（已在运行的同端口服务会被复用）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

LOG_DIR="$ROOT/.dev"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
BACKEND_URL="http://127.0.0.1:${BACKEND_PORT}"
FRONTEND_URL="http://127.0.0.1:${FRONTEND_PORT}"
HEALTH_URL="${BACKEND_URL}/api/health"

USE_DOCKER=1
FORCE_INSTALL=0
OPEN_BROWSER=1

BACKEND_PID=""
FRONTEND_PID=""
TAIL_PID=""
CLEANED=0

info() { printf '[dev] %s\n' "$*"; }
warn() { printf '[dev][warn] %s\n' "$*" >&2; }
die() { printf '[dev][error] %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
CodeHive 一键启动

用法：bash scripts/start-all.sh [选项]

  --install     强制同步后端依赖（uv sync）并安装前端依赖（npm install）
  --no-docker   不启动 Postgres 容器，使用 .env 中已有的 DATABASE_URL
  --no-open     就绪后不自动打开浏览器
  -h, --help    显示本帮助

环境变量：
  BACKEND_PORT   后端端口，默认 8000
  FRONTEND_PORT  前端端口，默认 5173
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --install) FORCE_INSTALL=1 ;;
    --no-docker) USE_DOCKER=0 ;;
    --no-open) OPEN_BROWSER=0 ;;
    --open) OPEN_BROWSER=1 ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      printf '未知参数：%s\n\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

is_windows() {
  case "${OSTYPE:-}" in
    msys* | cygwin*) return 0 ;;
  esac
  [ "${OS:-}" = "Windows_NT" ]
}

stop_service() {
  local pid="$1" port="${2:-}" winpid="" port_pids=""
  [ -n "$pid" ] || return 0

  if kill -0 "$pid" 2>/dev/null; then
    if is_windows && command -v taskkill >/dev/null 2>&1; then
      # Git Bash 的 $! 是 MSYS PID，taskkill 需要 Windows PID；用 ps -W 映射后整棵树杀掉。
      winpid="$(ps -W 2>/dev/null | awk -v p="$pid" '$1 == p { print $4; exit }' || true)"
      if [ -n "$winpid" ]; then
        taskkill //PID "$winpid" //T //F >/dev/null 2>&1 || true
      fi
      kill "$pid" 2>/dev/null || true
    else
      kill "$pid" 2>/dev/null || true
      sleep 1
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi

  # Windows 下子 Shell 启动的 python/node 可能脱离 MSYS PID 树，按本次独占的监听端口做兜底清理。
  if [ -n "$port" ] && is_windows && command -v powershell.exe >/dev/null 2>&1; then
    port_pids="$(
      powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique" 2>/dev/null \
        | tr -d '\r' || true
    )"
    for p in $port_pids; do
      [ -n "$p" ] && taskkill //PID "$p" //T //F >/dev/null 2>&1 || true
    done
  fi
}

cleanup() {
  [ "$CLEANED" -eq 1 ] && return 0
  CLEANED=1
  printf '\n'
  if [ -n "$TAIL_PID" ] && kill -0 "$TAIL_PID" 2>/dev/null; then
    kill "$TAIL_PID" 2>/dev/null || true
  fi
  if [ -n "$FRONTEND_PID" ]; then
    info "停止前端（pid=$FRONTEND_PID）"
    stop_service "$FRONTEND_PID" "$FRONTEND_PORT"
  fi
  if [ -n "$BACKEND_PID" ]; then
    info "停止后端（pid=$BACKEND_PID）"
    stop_service "$BACKEND_PID" "$BACKEND_PORT"
  fi
}
trap cleanup EXIT INT TERM

find_venv_python() {
  if [ -x "$ROOT/backend/.venv/Scripts/python.exe" ]; then
    printf '%s\n' "$ROOT/backend/.venv/Scripts/python.exe"
  elif [ -x "$ROOT/backend/.venv/bin/python" ]; then
    printf '%s\n' "$ROOT/backend/.venv/bin/python"
  fi
}

# 检查本机端口是否已被监听占用。
port_in_use() {
  local port="$1"
  "$PYTHON" - "$port" <<'PY' >/dev/null 2>&1
import socket
import sys

port = int(sys.argv[1])
try:
    with socket.create_connection(("127.0.0.1", port), timeout=0.5):
        raise SystemExit(0)
except OSError:
    raise SystemExit(1)
PY
}

# 检查 URL 是否就绪；绕过系统/环境变量代理，避免代理拦截 127.0.0.1 探活。
check_url() {
  local url="$1" need_db="${2:-0}"
  "$PYTHON" - "$url" "$need_db" <<'PY' >/dev/null 2>&1
import json
import sys
import urllib.request

url, need_db = sys.argv[1], sys.argv[2] == "1"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(url, timeout=2) as response:
        if response.status >= 400:
            raise SystemExit(1)
        if need_db and json.load(response).get("database") != "up":
            raise SystemExit(1)
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
raise SystemExit(0)
PY
}

wait_for() {
  local label="$1" url="$2" need_db="$3" timeout="$4" pid="${5:-}"
  local i
  for ((i = 1; i <= timeout; i++)); do
    if check_url "$url" "$need_db"; then
      return 0
    fi
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
      warn "$label 进程已提前退出（pid=$pid）"
      return 1
    fi
    sleep 1
  done
  warn "$label 在 ${timeout}s 内未就绪"
  return 1
}

compose() {
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
  else
    return 127
  fi
}

launch_browser() {
  local url="$1"
  if is_windows && command -v cmd.exe >/dev/null 2>&1; then
    cmd.exe /c start "" "$url" >/dev/null 2>&1 || true
  elif command -v open >/dev/null 2>&1; then
    open "$url" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$url" >/dev/null 2>&1 || true
  else
    warn "未找到浏览器启动命令，请手动打开 $url"
  fi
}

mkdir -p "$LOG_DIR"

# 0. .env
if [ ! -f .env ]; then
  [ -f .env.example ] || die "缺少 .env 与 .env.example"
  cp .env.example .env
  info "已从 .env.example 创建 .env（可按需修改 DATABASE_URL / LLM_*）"
fi

# 1. 后端依赖
PYTHON="$(find_venv_python)"
if [ -z "$PYTHON" ] || [ "$FORCE_INSTALL" -eq 1 ]; then
  command -v uv >/dev/null 2>&1 ||
    die "未找到 backend/.venv，且未安装 uv。请安装 uv 后重试：https://docs.astral.sh/uv/"
  info "同步后端依赖（uv sync）"
  (cd backend && uv sync)
  PYTHON="$(find_venv_python)"
fi
[ -n "$PYTHON" ] || die "后端虚拟环境不可用（backend/.venv）"

# 2. 前端依赖
if [ "$FORCE_INSTALL" -eq 1 ] || [ ! -d frontend/node_modules ]; then
  command -v npm >/dev/null 2>&1 || die "未找到 npm，请安装 Node.js 20+"
  info "安装前端依赖（npm install）"
  (cd frontend && npm install --no-audit --no-fund)
fi

# 3. Postgres
if [ "$USE_DOCKER" -eq 1 ]; then
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    info "启动 Postgres（docker compose）"
    compose up -d postgres || die "docker compose 启动 Postgres 失败"
    pg_ok=0
    for ((i = 1; i <= 60; i++)); do
      if compose exec -T postgres pg_isready -U codehive -d codehive >/dev/null 2>&1; then
        pg_ok=1
        break
      fi
      sleep 1
    done
    if [ "$pg_ok" -eq 1 ]; then
      info "Postgres 就绪（127.0.0.1:5433）"
    else
      warn "Postgres 60s 内未就绪，继续尝试启动后端"
    fi
  else
    warn "Docker 未运行，跳过 Postgres；请确认 .env 的 DATABASE_URL 指向可用数据库"
  fi
fi

# 4. 后端
if check_url "$HEALTH_URL" 1; then
  info "后端已在 ${BACKEND_URL} 运行，复用"
elif check_url "$HEALTH_URL" 0; then
  die "检测到 ${BACKEND_URL} 已有后端在运行，但数据库连接未就绪（database != up）。请先停止旧后端或检查 Postgres / DATABASE_URL。"
elif port_in_use "$BACKEND_PORT"; then
  die "端口 ${BACKEND_PORT} 已被其他进程占用，请释放端口或通过 BACKEND_PORT=... 指定其他端口。"
else
  info "启动后端：${BACKEND_URL}"
  reload_flag=""
  # Windows 下 uvicorn --reload 会强制使用 SelectorEventLoop，导致 asyncio 子进程
  # （git/索引/沙箱/终端）抛出 NotImplementedError；默认关闭，可用 BACKEND_RELOAD=1 覆写。
  if [ "${BACKEND_RELOAD:-}" = "1" ]; then
    reload_flag="--reload"
  elif [ "${BACKEND_RELOAD:-}" = "0" ]; then
    reload_flag=""
  else
    case "${OSTYPE:-}" in
      msys*|cygwin*|win32*) reload_flag="" ;;
      *) reload_flag="--reload" ;;
    esac
  fi
  (
    cd backend
    exec "$PYTHON" -m uvicorn app.main:app $reload_flag --host 127.0.0.1 --port "$BACKEND_PORT"
  ) >"$LOG_DIR/backend.log" 2>&1 &
  BACKEND_PID=$!
  if ! wait_for "后端" "$HEALTH_URL" 1 180 "$BACKEND_PID"; then
    warn "后端最后 40 行日志："
    tail -n 40 "$LOG_DIR/backend.log" >&2 || true
    die "后端启动失败"
  fi
  info "后端就绪：${HEALTH_URL}"
fi

# 5. 前端
if check_url "$FRONTEND_URL/" 0; then
  info "前端已在 ${FRONTEND_URL} 运行，复用"
elif port_in_use "$FRONTEND_PORT"; then
  die "端口 ${FRONTEND_PORT} 已被其他进程占用，请释放端口或通过 FRONTEND_PORT=... 指定其他端口。"
else
  command -v npm >/dev/null 2>&1 || die "未找到 npm，请安装 Node.js 20+"
  info "启动前端：${FRONTEND_URL}"
  (
    cd frontend
    exec env BACKEND_PORT="$BACKEND_PORT" VITE_BACKEND_URL="$BACKEND_URL" \
      npm run dev -- --host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort
  ) >"$LOG_DIR/frontend.log" 2>&1 &
  FRONTEND_PID=$!
  if ! wait_for "前端" "$FRONTEND_URL/" 0 120 "$FRONTEND_PID"; then
    warn "前端最后 40 行日志："
    tail -n 40 "$LOG_DIR/frontend.log" >&2 || true
    die "前端启动失败"
  fi
  info "前端就绪：${FRONTEND_URL}"
fi

printf '\n'
info "全部服务已就绪"
printf '  前端  %s\n' "$FRONTEND_URL"
printf '  后端  %s\n' "$HEALTH_URL"
printf '  日志  %s\n' "$LOG_DIR"
printf '  停止  Ctrl+C\n\n'

if [ "$OPEN_BROWSER" -eq 1 ]; then
  launch_browser "$FRONTEND_URL"
fi

TAIL_FILES=()
[ -n "$BACKEND_PID" ] && TAIL_FILES+=("$LOG_DIR/backend.log")
[ -n "$FRONTEND_PID" ] && TAIL_FILES+=("$LOG_DIR/frontend.log")

if [ "${#TAIL_FILES[@]}" -eq 0 ]; then
  info "两个服务均已在运行，本次没有新启进程。"
  exit 0
fi

info "跟踪日志中（Ctrl+C 停止本次启动的服务）"
tail -n +1 -F "${TAIL_FILES[@]}" &
TAIL_PID=$!
wait "$TAIL_PID" || true
