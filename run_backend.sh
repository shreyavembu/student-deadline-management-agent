#!/bin/bash
# Run only the FastAPI backend in the foreground (useful for watching its log).
# For normal use, ./start.sh starts both servers. API docs: http://127.0.0.1:8000/docs
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || { echo "No .venv found - see README.md (Installation)."; exit 1; }
exec .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port "${BACKEND_PORT:-8000}"
