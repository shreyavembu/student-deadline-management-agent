"""Reliability features: model cool-down, per-request time budget, per-thread
locking and the background-job API used by the Streamlit UI.
The LLM is scripted (tests/fake_llm.py); provider errors are simulated."""
import time

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from backend import database
from backend.agent.graph import LLMUnavailableError
from backend.agent.service import StudyAgent, ThreadBusyError
from backend.main import app
from tests.fake_llm import answer, make_model, tool_call


def _raise(message):
    def step(_messages):
        raise RuntimeError(message)
    return step


def _slow_answer(text, seconds):
    def step(_messages):
        time.sleep(seconds)
        return answer(text)
    return step


def test_overloaded_model_is_skipped_for_rest_of_request(demo_tasks, checkpointer):
    """After a 503 the main model is put on cool-down, so the second planning step
    goes straight to the fallback instead of waiting on the overloaded model again."""
    main = make_model([_raise("503 UNAVAILABLE high demand")])
    backup = make_model([tool_call("get_student_tasks"), answer("From backup.")])
    res = StudyAgent(main, checkpointer, fallback_llms=[backup]).run("What now?", "t-cool")
    assert res.reply == "From backup."
    assert len(main.calls) == 1          # tried once, then skipped
    assert len(backup.calls) == 2        # handled both planning steps


def test_time_budget_stops_new_model_calls(demo_tasks, checkpointer):
    agent = StudyAgent(make_model([answer("never reached")]), checkpointer, turn_budget_seconds=1e-6)
    time.sleep(0.01)
    with pytest.raises(LLMUnavailableError, match="time budget"):
        agent.run("hi", "t-budget")


def test_same_thread_cannot_run_twice_at_once(demo_tasks, checkpointer):
    agent = StudyAgent(make_model([answer("ok")]), checkpointer)
    lock = agent._lock_for("t-busy")
    lock.acquire()
    try:
        assert agent.is_busy("t-busy")
        with pytest.raises(ThreadBusyError):
            agent.run("hello", "t-busy")
    finally:
        lock.release()
    assert agent.run("hello", "t-busy").reply == "ok"   # works once the thread is free


# ---------------------------------------------------------------------------
# Background job API
# ---------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path):
    database.set_db_path(tmp_path / "jobs.db")
    with TestClient(app) as c:
        yield c


def _wait(client, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_async_agent_run_returns_job_and_result(client):
    client.app.state.agent = StudyAgent(make_model([answer("Async hello.")]), InMemorySaver())
    r = client.post("/agent/run/async", json={"message": "hi", "thread_id": "async-1"})
    assert r.status_code == 202 and r.json()["status"] == "running"
    job = _wait(client, r.json()["job_id"])
    assert job["status"] == "done" and job["result"]["reply"] == "Async hello."
    # The conversation is in the checkpointer and listed as a thread.
    threads = client.get("/agent/threads").json()
    assert threads[0]["thread_id"] == "async-1" and threads[0]["title"] == "hi"
    assert threads[0]["running_job_id"] is None


def test_duplicate_submission_on_same_thread_is_rejected(client):
    client.app.state.agent = StudyAgent(make_model([_slow_answer("slow", 0.5)]), InMemorySaver())
    first = client.post("/agent/run/async", json={"message": "a", "thread_id": "dup"}).json()
    second = client.post("/agent/run/async", json={"message": "a", "thread_id": "dup"})
    assert second.status_code == 409
    assert second.json()["detail"]["job_id"] == first["job_id"]   # UI can keep polling the first job
    assert _wait(client, first["job_id"])["result"]["reply"] == "slow"


def test_async_job_reports_all_models_unavailable(client):
    main = make_model([_raise("429 RESOURCE_EXHAUSTED quota")])
    backup = make_model([_raise("503 UNAVAILABLE")])
    client.app.state.agent = StudyAgent(main, InMemorySaver(), fallback_llms=[backup])
    job_id = client.post("/agent/run/async", json={"message": "hi", "thread_id": "down"}).json()["job_id"]
    job = _wait(client, job_id)
    assert job["status"] == "error" and job["error_status"] == 503
    assert "429 quota exhausted" in job["error"] and "503 overloaded" in job["error"]


def test_async_generate_and_approve_without_llm(client):
    client.app.state.agent = None
    client.app.state.agent_error = "no key"
    gen = _wait(client, client.post("/schedule/generate/async", json={"days": 5}).json()["job_id"])
    sched = gen["result"]["proposed_schedule"]
    assert gen["status"] == "done" and sched["validation_passed"]
    appr = _wait(client, client.post("/schedule/approve/async",
                                     json={"approved": True, "schedule_id": sched["id"]}).json()["job_id"])
    assert appr["result"]["proposed_schedule"]["status"] == "approved"


def test_unknown_job_is_404(client):
    assert client.get("/jobs/doesnotexist").status_code == 404
