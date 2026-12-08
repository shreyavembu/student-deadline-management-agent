#!/bin/bash
# Run only the Streamlit frontend in the foreground (start the backend first).
# For normal use, ./start.sh starts both servers.
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || { echo "No .venv found - see README.md (Installation)."; exit 1; }
exec .venv/bin/python -m streamlit run frontend/app.py --server.port "${FRONTEND_PORT:-8501}"
