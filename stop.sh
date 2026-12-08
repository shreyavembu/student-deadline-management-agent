#!/bin/bash
# Stop the backend and frontend started by ./start.sh (or run_backend.sh / run_frontend.sh).
#
# Safety: a process is only stopped if its command line is this project's server
# AND it was started from this project folder. Nothing else is ever touched.
set -u
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
RUN_DIR="$ROOT/.run"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-8501}"

is_ours() {
  local cmd cwd
  cmd="$(ps -p "$1" -o command= 2>/dev/null)"
  cwd="$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
  [[ "$cmd" == *"$2"* && "$cwd" == "$ROOT" ]]
}

stop_one() {  # name pattern port
  local name="$1" pattern="$2" port="$3" pid="" i
  [ -f "$RUN_DIR/$name.pid" ] && pid="$(cat "$RUN_DIR/$name.pid")"
  # Not started by start.sh? Look for this project's server on its port instead.
  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    pid="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null | head -n 1)"
  fi
  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    echo "  · $name is not running"
  elif ! is_ours "$pid" "$pattern"; then
    echo "  ! port $port is used by another program (pid $pid); leaving it alone"
  else
    kill "$pid"
    for ((i = 0; i < 20; i++)); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid"; fi
    echo "  ✓ stopped $name (pid $pid)"
  fi
  rm -f "$RUN_DIR/$name.pid"
}

echo ""
echo "Deadline Agent · stopping"
stop_one frontend "frontend/app.py" "$FRONTEND_PORT"
stop_one backend "backend.main:app" "$BACKEND_PORT"
echo ""
