"""FastAPI endpoint tests (TestClient). The agent uses the scripted model."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from backend import database
from backend.agent.service import StudyAgent
from backend.main import app
from backend.models import RequestAnalysis
from tests.fake_llm import answer, make_model, tool_call


@pytest.fixture()
def client(tmp_path):
    database.set_db_path(tmp_path / "api.db")
    with TestClient(app) as c:
        yield c


def _deadline(days):
    return (datetime.now() + timedelta(days=days)).replace(microsecond=0).isoformat()


def test_health_and_seed(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert len(client.get("/tasks").json()) == 6   # demo data inserted once


def test_task_crud(client):
    body = {"title": "API task", "task_type": "Examination", "deadline": _deadline(3),
            "estimated_hours": 4, "importance": "High", "difficulty": "Hard"}
    r = client.post("/tasks", json=body)
    assert r.status_code == 201
    tid = r.json()["id"]
    r = client.patch(f"/tasks/{tid}", json={"remaining_hours": 2.5})
    assert r.status_code == 200 and r.json()["remaining_hours"] == 2.5
    assert client.post(f"/tasks/{tid}/complete").json()["status"] == "completed"
    assert client.delete(f"/tasks/{tid}").status_code == 204
    assert client.get(f"/tasks/{tid}").status_code == 404
    assert client.patch("/tasks/9999", json={"title": "x"}).status_code == 404


def test_validation_errors_return_422(client):
    bad = {"title": "", "deadline": "tomorrow", "estimated_hours": -1}
    assert client.post("/tasks", json=bad).status_code == 422
    assert client.put("/preferences", json={"study_start_time": "22:00", "study_end_time": "08:00"}).status_code == 422
    assert client.post("/schedule/approve", json={"approved": True}).status_code == 422


def test_preferences_roundtrip(client):
    prefs = {"daily_study_hours": 3, "study_start_time": "18:00", "study_end_time": "22:00",
             "study_days": ["Monday", "Wednesday"], "session_minutes": 45, "break_minutes": 15,
             "unavailable_dates": [str(datetime.now().date() + timedelta(days=2))]}
    assert client.put("/preferences", json=prefs).status_code == 200
    got = client.get("/preferences").json()
    assert got["session_minutes"] == 45 and got["study_days"] == ["Monday", "Wednesday"]


def test_dashboard_and_priorities(client):
    d = client.get("/dashboard").json()
    assert d["total"] == 6 and d["completed"] == 1 and d["overdue"] == 1
    pr = client.get("/priorities").json()
    assert pr[0]["score"] >= pr[-1]["score"]


def test_agent_endpoints_without_llm_return_503(client):
    client.app.state.agent = None
    client.app.state.agent_error = "GOOGLE_API_KEY is not set"
    r = client.post("/agent/run", json={"message": "hi", "thread_id": "x"})
    assert r.status_code == 503 and "GOOGLE_API_KEY" in r.json()["detail"]


def test_schedule_generate_fallback_and_direct_approval(client):
    client.app.state.agent = None
    client.app.state.agent_error = "no key"
    r = client.post("/schedule/generate", json={"days": 7})
    assert r.status_code == 200
    data = r.json()
    assert data["llm_used"] is False and data["proposed_schedule"]["validation_passed"]
    sid = data["proposed_schedule"]["id"]
    r = client.post("/schedule/approve", json={"approved": True, "schedule_id": sid})
    assert r.status_code == 200 and r.json()["proposed_schedule"]["status"] == "approved"
    assert client.get("/schedule/current").json()["approved"]["id"] == sid
    # Approving twice is a conflict.
    assert client.post("/schedule/approve", json={"approved": True, "schedule_id": sid}).status_code == 409


def test_agent_run_and_approve_via_api(client):
    model = make_model([tool_call("create_study_schedule", {"days": 7}), answer("Plan ready.")],
                       [RequestAnalysis(intent="create_schedule", summary="plan", needs_schedule=True)])
    client.app.state.agent = StudyAgent(model, InMemorySaver())
    r = client.post("/schedule/generate", json={"thread_id": "planner-1", "days": 7})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "awaiting_approval" and body["llm_used"] is True
    assert client.get("/agent/pending/planner-1").json()["awaiting_approval"] is True

    r = client.post("/schedule/approve", json={"thread_id": "planner-1", "approved": True})
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert client.get("/schedule/current").json()["approved"]["id"] == body["proposed_schedule"]["id"]
    history = client.get("/agent/history/planner-1").json()
    assert history[0]["role"] == "user" and history[-1]["role"] == "assistant"
    assert "mermaid" in client.get("/agent/graph").json()


def test_mark_session_completed(client):
    client.app.state.agent = None
    sched = client.post("/schedule/generate", json={"days": 7}).json()["proposed_schedule"]
    entry = sched["entries"][0]
    before = client.get(f"/tasks/{entry['task_id']}").json()["remaining_hours"]
    r = client.patch(f"/schedule/entries/{entry['id']}", json={"status": "completed"})
    assert r.status_code == 200
    after = client.get(f"/tasks/{entry['task_id']}").json()["remaining_hours"]
    assert after == pytest.approx(before - entry["duration_minutes"] / 60)
