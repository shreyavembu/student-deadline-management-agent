#!/bin/bash
# Start the Student Deadline Management Agent: FastAPI backend + Streamlit frontend.
#
#   ./start.sh               start both (in the background) and open the browser
#   ./start.sh --no-browser  start both without opening the browser
#
# Both servers run as separate background processes, so closing this terminal
# does not stop them. Stop them with ./stop.sh. Logs are written to logs/.
set -u
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
PY="$ROOT/.venv/bin/python"          # always the project's own Python, never the system one
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-8501}"
RUN_DIR="$ROOT/.run"
LOG_DIR="$ROOT/logs"
OPEN_BROWSER=1
[ "${1:-}" = "--no-browser" ] && OPEN_BROWSER=0

ok()   { printf "  \033[32m✓\033[0m %s\n" "$1"; }
warn() { printf "  \033[33m!\033[0m %s\n" "$1"; }
fail() { printf "  \033[31m✗\033[0m %s\n" "$1"; shift; for line in "$@"; do printf "      %s\n" "$line"; done; exit 1; }

# PID listening on a TCP port (empty if free).
port_pid() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1; }
# True if a PID is this project's own process (matching command AND started in this folder).
is_ours() {
  local cmd cwd
  cmd="$(ps -p "$1" -o command= 2>/dev/null)"
  cwd="$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
  [[ "$cmd" == *"$2"* && "$cwd" == "$ROOT" ]]
}
# Wait until a URL answers, while the process is still alive.
wait_for() {  # url pid seconds
  local i
  for ((i = 0; i < $3 * 2; i++)); do
    curl -sf -o /dev/null "$1" && return 0
    kill -0 "$2" 2>/dev/null || return 1
    sleep 0.5
  done
  return 1
}

echo ""
echo "Deadline Agent · starting"
echo ""
mkdir -p "$RUN_DIR" "$LOG_DIR"

# 1. Virtual environment --------------------------------------------------------
[ -x "$PY" ] || fail "No virtual environment found at .venv" \
  "Create it once with:" \
  "  python3.11 -m venv .venv" \
  "  .venv/bin/pip install -r requirements.txt"
ok "Virtual environment: $("$PY" --version 2>&1)"

# 2. Dependencies -----------------------------------------------------------------
MISSING="$("$PY" - <<'EOF' 2>/dev/null
import importlib
mods = ["fastapi", "uvicorn", "streamlit", "altair", "requests", "pydantic", "dotenv", "langchain",
        "langchain_core", "langgraph", "langgraph.checkpoint.sqlite", "langchain_google_genai"]
missing = []
for m in mods:
    try:
        importlib.import_module(m)
    except Exception:
        missing.append(m)
print(" ".join(missing))
EOF
)"
[ $? -eq 0 ] || fail "Could not run Python from .venv" "Recreate the environment (see README.md)."
[ -z "$MISSING" ] || fail "Missing Python packages: $MISSING" "Install them with:" "  .venv/bin/pip install -r requirements.txt"
ok "Required packages installed"

# 3 + 4. .env and API key (the key itself is never printed) ------------------------
[ -f "$ROOT/.env" ] || fail "No .env file found" "Create it with:  cp .env.example .env" \
  "then put your Gemini key after GOOGLE_API_KEY= (https://aistudio.google.com/app/apikey)"
KEY_STATE="$("$PY" -c 'from backend import config; print("set" if config.llm_configured() else "missing")' 2>/dev/null)"
if [ "$KEY_STATE" = "set" ]; then
  ok ".env found · GOOGLE_API_KEY is set"
else
  warn ".env found · GOOGLE_API_KEY is empty: the app will run, but chat and AI planning are disabled"
fi

# 5 + 6. Backend ------------------------------------------------------------------
PID="$(port_pid "$BACKEND_PORT")"
if [ -n "$PID" ]; then
  if is_ours "$PID" "backend.main:app"; then
    ok "Backend already running on port $BACKEND_PORT (pid $PID)"
  else
    fail "Port $BACKEND_PORT is already used by another program: $(ps -p "$PID" -o comm= 2>/dev/null)" \
      "Close that program, or start on other ports, e.g.:" \
      "  BACKEND_PORT=8010 FRONTEND_PORT=8511 ./start.sh"
  fi
else
  nohup "$PY" -m uvicorn backend.main:app --host 127.0.0.1 --port "$BACKEND_PORT" \
    > "$LOG_DIR/backend.log" 2>&1 &
  PID=$!
  echo "$PID" > "$RUN_DIR/backend.pid"
  if wait_for "http://127.0.0.1:$BACKEND_PORT/health" "$PID" 40; then
    ok "Backend started on http://127.0.0.1:$BACKEND_PORT (pid $PID)"
  else
    echo ""; tail -n 15 "$LOG_DIR/backend.log" | sed 's/^/      /'
    fail "The backend did not start. The last lines of logs/backend.log are shown above."
  fi
fi
HEALTH="$(curl -s "http://127.0.0.1:$BACKEND_PORT/health")"
"$PY" - "$HEALTH" <<'EOF'
import json, sys
h = json.loads(sys.argv[1])
if h.get("llm_configured"):
    fb = len(h.get("llm_fallback_models") or [])
    print(f"  \033[32m✓\033[0m Gemini agent ready: {h['llm_model']} (+{fb} fallback model{'s' if fb != 1 else ''})")
else:
    print("  \033[33m!\033[0m Gemini agent not available: " + str(h.get("llm_message") or "")[:160])
EOF

# 7. Frontend -----------------------------------------------------------------------
PID="$(port_pid "$FRONTEND_PORT")"
if [ -n "$PID" ]; then
  if is_ours "$PID" "frontend/app.py"; then
    ok "Frontend already running on port $FRONTEND_PORT (pid $PID)"
  else
    fail "Port $FRONTEND_PORT is already used by another program: $(ps -p "$PID" -o comm= 2>/dev/null)" \
      "Close that program, or start on another port:  FRONTEND_PORT=8511 ./start.sh"
  fi
else
  BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" nohup "$PY" -m streamlit run frontend/app.py \
    --server.port "$FRONTEND_PORT" --server.headless true --browser.gatherUsageStats false \
    > "$LOG_DIR/frontend.log" 2>&1 &
  PID=$!
  echo "$PID" > "$RUN_DIR/frontend.pid"
  if wait_for "http://localhost:$FRONTEND_PORT/_stcore/health" "$PID" 40; then
    ok "Frontend started on http://localhost:$FRONTEND_PORT (pid $PID)"
  else
    echo ""; tail -n 15 "$LOG_DIR/frontend.log" | sed 's/^/      /'
    fail "The frontend did not start. The last lines of logs/frontend.log are shown above."
  fi
fi

# 8. Browser ------------------------------------------------------------------------
URL="http://localhost:$FRONTEND_PORT"
if [ "$OPEN_BROWSER" = "1" ] && command -v open > /dev/null; then
  open "$URL" && ok "Opened $URL in your browser"
fi

echo ""
echo "  App:       $URL"
echo "  API docs:  http://127.0.0.1:$BACKEND_PORT/docs"
echo "  Logs:      logs/backend.log, logs/frontend.log"
echo "  Stop with: ./stop.sh"
echo ""
