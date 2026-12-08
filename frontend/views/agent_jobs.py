"""Running long agent requests without freezing or losing them.

Flow:
  1. start()  - POST to an /async endpoint; the backend replies at once with a job id.
                The job id is stored in st.session_state[<key>:job].
  2. poll()   - a st.fragment re-runs every POLL_SECONDS and asks GET /jobs/{id}.
                While the job runs it shows a loading card; nothing else is blocked.
  3. When the job finishes, its result (or error) is stored in session_state
     and the page re-runs once to show it.

Because the job lives in the backend, a Streamlit re-render (or even closing
the tab) cannot lose the reply: the conversation is saved in the LangGraph
checkpoint regardless. Polling stops after MAX_WAIT_SECONDS so the UI never
waits forever (the backend's own time budget is shorter, 150 s by default).
"""
from __future__ import annotations

import time

import streamlit as st

from frontend import api_client as api
from frontend.views.theme import working

POLL_SECONDS = 1.5
MAX_WAIT_SECONDS = 240


def start(key: str, submit) -> None:
    """submit() must call one of the api.*_async functions."""
    st.session_state.pop(f"{key}:error", None)
    try:
        job = submit()
    except api.ApiError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        if exc.status == 409 and detail.get("job_id"):
            job = {"job_id": detail["job_id"]}  # already running: follow that job instead
        else:
            st.session_state[f"{key}:error"] = exc
            return
    st.session_state[f"{key}:job"] = {"job_id": job["job_id"], "started": time.time()}


def adopt(key: str, job_id: str) -> None:
    """Follow a job that was started earlier (e.g. before the page was refreshed)."""
    if not running(key):
        st.session_state[f"{key}:job"] = {"job_id": job_id, "started": time.time()}


def running(key: str) -> bool:
    return f"{key}:job" in st.session_state


def take_result(key: str):
    return st.session_state.get(f"{key}:result")


def take_error(key: str):
    return st.session_state.pop(f"{key}:error", None)


def poll(key: str, title: str, sub: str) -> None:
    """Show a loading card and check the job every POLL_SECONDS until it finishes."""
    if not running(key):
        return

    @st.fragment(run_every=POLL_SECONDS)
    def _poll():
        info = st.session_state.get(f"{key}:job")
        if not info:
            return
        elapsed = time.time() - info["started"]
        try:
            job = api.job(info["job_id"])
        except api.ApiError as exc:
            if exc.status == 404:  # backend restarted and forgot the job
                _finish(key, error=api.ApiError(0, "The backend restarted while the agent was working. "
                                                   "Anything already done is saved; please try again."))
            elif elapsed > MAX_WAIT_SECONDS:
                _finish(key, error=exc)
            else:
                working("Reconnecting to the backend…", f"{elapsed:.0f} s")
            return
        if job["status"] == "running":
            if elapsed > MAX_WAIT_SECONDS:
                _finish(key, error=api.ApiError(0, f"Still working after {MAX_WAIT_SECONDS // 60} minutes, so the "
                                                   "page stopped waiting. The reply will be saved to the "
                                                   "conversation when it finishes; reopen the page to see it."))
                return
            working(title, f"{sub} · {elapsed:.0f} s" if sub else f"{elapsed:.0f} s")
            return
        if job["status"] == "done":
            _finish(key, result=job["result"])
        else:
            _finish(key, error=api.ApiError(job.get("error_status") or 500, job.get("error") or "Unknown error"))

    _poll()


def _finish(key: str, result=None, error=None) -> None:
    st.session_state.pop(f"{key}:job", None)
    if error is not None:
        st.session_state[f"{key}:error"] = error
    else:
        st.session_state[f"{key}:result"] = result
    st.rerun()  # full-page re-run so the new state appears everywhere
