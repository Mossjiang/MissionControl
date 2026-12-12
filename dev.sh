#!/usr/bin/env bash
#
# Local launcher for Jira Mission Control.
#
#   ./dev.sh              # start backend + web UI
#   ./dev.sh start
#   ./dev.sh stop
#   ./dev.sh restart
#   ./dev.sh status
#   ./dev.sh logs [backend|web]
#
# State (pid files and logs) lives in .dev/ and is gitignored.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

BACKEND_PORT=8787
WEB_PORT=5174
BACKEND_URL="http://127.0.0.1:${BACKEND_PORT}"
WEB_URL="http://127.0.0.1:${WEB_PORT}"

STATE_DIR="$ROOT/.dev"
BACKEND_PID_FILE="$STATE_DIR/backend.pid"
WEB_PID_FILE="$STATE_DIR/web.pid"
BACKEND_LOG="$STATE_DIR/backend.log"
WEB_LOG="$STATE_DIR/web.log"

UVICORN="$ROOT/.venv/bin/uvicorn"
VITE="$ROOT/web/node_modules/.bin/vite"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

pid_alive() { kill -0 "$1" 2>/dev/null; }

read_pid() {
  local file="$1"
  [ -s "$file" ] || return 1
  tr -dc '0-9' <"$file" | head -c 32
}

# A PID alone is not enough: verify cmdline and cwd before signalling it.
pid_matches() {
  local pid="$1" needle="$2" expected_cwd="$3"
  pid_alive "$pid" || return 1
  [ "$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)" = "$expected_cwd" ] || return 1
  tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -q -- "$needle"
}

port_busy() {
  ss -H -ltn "sport = :$1" 2>/dev/null | grep -q .
}

port_owner() {
  ss -H -ltnp "sport = :$1" 2>/dev/null | sed -n '1p'
}

wait_http() {
  local url="$1" seconds="$2" pid="$3"
  local deadline=$((SECONDS + seconds))
  while ((SECONDS < deadline)); do
    if curl -fsS --max-time 2 -o /dev/null "$url" 2>/dev/null; then
      return 0
    fi
    pid_alive "$pid" || return 1
    sleep 0.2
  done
  return 1
}

start_backend() {
  local pid
  if pid="$(read_pid "$BACKEND_PID_FILE")" && pid_alive "$pid"; then
    if pid_matches "$pid" uvicorn "$ROOT"; then
      say "backend  already running (pid $pid)"
      wait_http "$BACKEND_URL/health" 10 "$pid" ||
        warn "backend process is up but /health is not responding"
      return 0
    fi
    warn "removing stale backend pid file (pid $pid is not this project's uvicorn)"
    rm -f "$BACKEND_PID_FILE"
  fi

  port_busy "$BACKEND_PORT" &&
    fail "port $BACKEND_PORT is already in use: $(port_owner "$BACKEND_PORT")"
  [ -x "$UVICORN" ] || fail "missing $UVICORN; run: uv sync"
  [ -f "$ROOT/.env" ] || fail "missing .env; copy .env.example to .env and fill it in"
  mkdir -p "$STATE_DIR"

  nohup "$UVICORN" app.main:app \
    --host 0.0.0.0 \
    --port "$BACKEND_PORT" \
    --env-file "$ROOT/.env" \
    >"$BACKEND_LOG" 2>&1 </dev/null &
  pid=$!
  echo "$pid" >"$BACKEND_PID_FILE"

  if ! wait_http "$BACKEND_URL/health" 40 "$pid"; then
    say "backend failed to become healthy; last log lines:" >&2
    tail -n 40 "$BACKEND_LOG" >&2 || true
    kill "$pid" 2>/dev/null || true
    rm -f "$BACKEND_PID_FILE"
    return 1
  fi
  say "backend  $BACKEND_URL  (pid $pid)"
}

start_web() {
  local pid
  if pid="$(read_pid "$WEB_PID_FILE")" && pid_alive "$pid"; then
    if pid_matches "$pid" vite "$ROOT/web"; then
      say "web      already running (pid $pid)"
      wait_http "$WEB_URL/" 10 "$pid" ||
        warn "web process is up but the page is not responding"
      return 0
    fi
    warn "removing stale web pid file (pid $pid is not this project's Vite)"
    rm -f "$WEB_PID_FILE"
  fi

  port_busy "$WEB_PORT" &&
    fail "port $WEB_PORT is already in use: $(port_owner "$WEB_PORT")"
  [ -x "$VITE" ] || fail "missing $VITE; run: npm --prefix web install"
  mkdir -p "$STATE_DIR"

  (
    cd "$ROOT/web"
    nohup "$VITE" --host 0.0.0.0 --port "$WEB_PORT" --strictPort \
      >"$WEB_LOG" 2>&1 </dev/null &
    echo "$!" >"$WEB_PID_FILE"
  )
  pid="$(read_pid "$WEB_PID_FILE")"

  if ! wait_http "$WEB_URL/" 30 "$pid"; then
    say "web UI failed to start; last log lines:" >&2
    tail -n 40 "$WEB_LOG" >&2 || true
    kill "$pid" 2>/dev/null || true
    rm -f "$WEB_PID_FILE"
    return 1
  fi
  say "web      $WEB_URL  (pid $pid)"
}

stop_one() {
  local name="$1" pid_file="$2" needle="$3" expected_cwd="$4"
  local pid
  if ! pid="$(read_pid "$pid_file")"; then
    say "$name not running"
    return 0
  fi
  if ! pid_alive "$pid"; then
    rm -f "$pid_file"
    say "$name not running (stale pid file cleaned)"
    return 0
  fi
  if ! pid_matches "$pid" "$needle" "$expected_cwd"; then
    warn "$name pid $pid does not look like this project; refusing to kill it"
    return 1
  fi

  kill "$pid" 2>/dev/null || true
  for _ in {1..50}; do
    pid_alive "$pid" || break
    sleep 0.1
  done
  if pid_alive "$pid"; then
    kill -9 "$pid" 2>/dev/null || true
    sleep 0.2
  fi
  rm -f "$pid_file"
  say "$name stopped"
}

do_start() {
  local started_at=$SECONDS
  mkdir -p "$STATE_DIR"
  start_backend
  start_web
  say ""
  say "Jira Mission Control ready in $((SECONDS - started_at))s"
  say "  Web UI  $WEB_URL"
  say "  API     $BACKEND_URL"
  say "  Logs    $STATE_DIR/backend.log, $STATE_DIR/web.log"
  say "  Stop    ./dev.sh stop"
}

do_stop() {
  local status=0
  stop_one "web" "$WEB_PID_FILE" vite "$ROOT/web" || status=1
  stop_one "backend" "$BACKEND_PID_FILE" uvicorn "$ROOT" || status=1
  return "$status"
}

status_one() {
  local name="$1" pid_file="$2" needle="$3" expected_cwd="$4" url="$5" port="$6"
  local pid
  if pid="$(read_pid "$pid_file")" && pid_alive "$pid" &&
    pid_matches "$pid" "$needle" "$expected_cwd"; then
    if curl -fsS --max-time 2 -o /dev/null "$url" 2>/dev/null; then
      say "$name: running (pid $pid) — $url"
    else
      say "$name: process running (pid $pid), health check failed — $url"
    fi
    return 0
  fi
  if port_busy "$port"; then
    say "$name: stopped (port $port held by another process: $(port_owner "$port"))"
  else
    say "$name: stopped"
  fi
}

do_status() {
  status_one "backend" "$BACKEND_PID_FILE" uvicorn "$ROOT" \
    "$BACKEND_URL/health" "$BACKEND_PORT"
  status_one "web" "$WEB_PID_FILE" vite "$ROOT/web" \
    "$WEB_URL/" "$WEB_PORT"
}

do_logs() {
  local target="${1:-all}"
  mkdir -p "$STATE_DIR"
  case "$target" in
    backend) tail -n "${LINES:-100}" "$BACKEND_LOG" 2>/dev/null || true ;;
    web) tail -n "${LINES:-100}" "$WEB_LOG" 2>/dev/null || true ;;
    all)
      say "== backend =="
      tail -n "${LINES:-60}" "$BACKEND_LOG" 2>/dev/null || true
      say ""
      say "== web =="
      tail -n "${LINES:-60}" "$WEB_LOG" 2>/dev/null || true
      ;;
    *) fail "unknown log target: $target (use backend, web, or all)" ;;
  esac
}

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
}

case "${1:-start}" in
  start) do_start ;;
  stop) do_stop ;;
  restart)
    do_stop
    do_start
    ;;
  status) do_status ;;
  logs) do_logs "${2:-all}" ;;
  help | -h | --help) usage ;;
  *)
    usage
    exit 2
    ;;
esac
