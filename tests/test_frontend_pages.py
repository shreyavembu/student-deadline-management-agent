"""Smoke test: every Streamlit page renders without an exception.

A real FastAPI backend runs in a background thread on a temporary database
(seeded demo data), and Streamlit's AppTest runs frontend/app.py against it.
The ?page= query parameter selects each page (see _page() in frontend/app.py).
No Gemini calls are made: page loads only read data.
"""
import socket
import threading
import time

import pytest
import requests
import uvicorn
from streamlit.testing.v1 import AppTest

from backend import database
from backend.main import app

PAGES = ["dashboard", "tasks", "planner", "chat", "preferences", "progress"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def backend_url(tmp_path_factory):
    database.set_db_path(tmp_path_factory.mktemp("ui") / "ui.db")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if requests.get(f"{url}/health", timeout=1).ok:
                break
        except requests.RequestException:
            time.sleep(0.1)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.mark.parametrize("page", PAGES)
def test_page_renders_without_exception(backend_url, page):
    from frontend import api_client
    api_client.BACKEND_URL = backend_url
    at = AppTest.from_file("../frontend/app.py", default_timeout=30)
    at.query_params["page"] = page
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    headings = " ".join(m.value for m in at.markdown)
    expected = {"dashboard": "Good", "tasks": "My Tasks", "planner": "AI Study Planner",
                "chat": "Chat with Agent", "preferences": "My Preferences", "progress": "Progress"}[page]
    assert expected in headings
