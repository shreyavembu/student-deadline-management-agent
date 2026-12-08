"""Thin HTTP client: the Streamlit UI talks ONLY to the FastAPI backend."""
from __future__ import annotations

import os

import requests

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
# Agent calls can take a while (several Gemini round trips).
AGENT_TIMEOUT = 180
TIMEOUT = 15


class ApiError(Exception):
    def __init__(self, status: int, detail):
        self.status = status
        self.detail = detail
        super().__init__(f"{status}: {detail}")


def _request(method: str, path: str, timeout: float = TIMEOUT, **kwargs):
    try:
        resp = requests.request(method, f"{BACKEND_URL}{path}", timeout=timeout, **kwargs)
    except requests.ConnectionError as exc:
        raise ApiError(0, f"Cannot reach the backend at {BACKEND_URL}. Is uvicorn running?") from exc
    except requests.Timeout as exc:
        raise ApiError(0, f"The backend did not answer within {timeout:.0f} seconds.") from exc
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except ValueError:
            detail = resp.text
        raise ApiError(resp.status_code, detail)
    return resp.json() if resp.content else None


# Health / dashboard
def health():
    return _request("GET", "/health", timeout=5)


def dashboard():
    return _request("GET", "/dashboard")


def priorities():
    return _request("GET", "/priorities")


# Tasks
def list_tasks(status=None):
    return _request("GET", "/tasks", params={"status": status} if status else None)


def create_task(payload: dict):
    return _request("POST", "/tasks", json=payload)


def update_task(task_id: int, payload: dict):
    return _request("PATCH", f"/tasks/{task_id}", json=payload)


def complete_task(task_id: int):
    return _request("POST", f"/tasks/{task_id}/complete")


def delete_task(task_id: int):
    return _request("DELETE", f"/tasks/{task_id}")


# Preferences
def get_preferences():
    return _request("GET", "/preferences")


def save_preferences(payload: dict):
    return _request("PUT", "/preferences", json=payload)


# Schedules
def generate_schedule(thread_id: str, days: int, instructions: str, exclude_holidays: bool):
    return _request("POST", "/schedule/generate", timeout=AGENT_TIMEOUT, json={
        "thread_id": thread_id, "days": days, "instructions": instructions,
        "exclude_public_holidays": exclude_holidays})


def approve_schedule(approved: bool, thread_id=None, schedule_id=None, feedback=""):
    return _request("POST", "/schedule/approve", timeout=AGENT_TIMEOUT, json={
        "approved": approved, "thread_id": thread_id, "schedule_id": schedule_id, "feedback": feedback})


def current_schedule():
    return _request("GET", "/schedule/current")


def list_schedules(limit=20):
    return _request("GET", "/schedules", params={"limit": limit})


def set_entry_status(entry_id: int, status: str):
    return _request("PATCH", f"/schedule/entries/{entry_id}", json={"status": status})


# Agent
def run_agent(message: str, thread_id: str):
    return _request("POST", "/agent/run", timeout=AGENT_TIMEOUT,
                    json={"message": message, "thread_id": thread_id})


def agent_history(thread_id: str):
    return _request("GET", f"/agent/history/{thread_id}")


def agent_pending(thread_id: str):
    return _request("GET", f"/agent/pending/{thread_id}")


def events(limit=20):
    return _request("GET", "/events", params={"limit": limit})


def holidays(start: str, end: str):
    return _request("GET", "/holidays", params={"start": start, "end": end}, timeout=20)


# Background jobs: start a long agent request, then poll GET /jobs/{id}
# (see frontend/views/agent_jobs.py and backend/jobs.py).
def run_agent_async(message: str, thread_id: str):
    return _request("POST", "/agent/run/async", json={"message": message, "thread_id": thread_id})


def generate_schedule_async(thread_id: str, days: int, instructions: str, exclude_holidays: bool):
    return _request("POST", "/schedule/generate/async", json={
        "thread_id": thread_id, "days": days, "instructions": instructions,
        "exclude_public_holidays": exclude_holidays})


def approve_schedule_async(approved: bool, thread_id=None, schedule_id=None, feedback=""):
    return _request("POST", "/schedule/approve/async", json={
        "approved": approved, "thread_id": thread_id, "schedule_id": schedule_id, "feedback": feedback})


def job(job_id: str):
    return _request("GET", f"/jobs/{job_id}", timeout=10)


def agent_threads(limit: int = 30):
    return _request("GET", "/agent/threads", params={"limit": limit})
