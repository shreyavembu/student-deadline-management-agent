"""FastAPI backend.

Run with:  uvicorn backend.main:app --reload --port 8000
Interactive API docs: http://127.0.0.1:8000/docs
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status

from backend import config, repository
from backend.agent.graph import LLMUnavailableError
from backend.agent.llm import LLMNotConfiguredError, create_fallback_llms, create_gemini_llm
from backend.agent.service import NoPendingApprovalError, StudyAgent, ThreadBusyError, create_checkpointer
from backend.database import get_db_path, init_db
from backend.holidays import get_holidays
from backend.jobs import JobConflictError, JobManager
from backend.models import (
    AgentResponse,
    AgentRunRequest,
    ChatMessage,
    DashboardStats,
    EntryStatusUpdate,
    PlanningEvent,
    Preferences,
    PriorityBreakdown,
    ScheduleApproveRequest,
    ScheduleEntry,
    ScheduleGenerateRequest,
    StudySchedule,
    Task,
    TaskCreate,
    TaskUpdate,
)
from backend.priority import rank_tasks
from backend.repository import NotFoundError
from backend.scheduler import describe_changes, generate_schedule, validate_schedule

log = logging.getLogger("student_agent")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Runs once at startup: create tables, seed demo data, build the agent ONCE."""
    init_db(seed=True)
    app.state.agent = None
    app.state.agent_error = None
    app.state.jobs = JobManager()
    try:
        app.state.agent = StudyAgent(create_gemini_llm(), create_checkpointer(),
                                     fallback_llms=create_fallback_llms())
        log.info("Agent ready (model %s)", config.GEMINI_MODEL)
    except LLMNotConfiguredError as exc:
        app.state.agent_error = str(exc)
        log.warning(str(exc))
    except Exception as exc:  # e.g. package/import problem - keep the CRUD API usable
        app.state.agent_error = f"Agent could not start: {type(exc).__name__}: {exc}"
        log.exception("Agent start failed")
    yield


app = FastAPI(title="Student Deadline Management Agent", version="1.0.0", lifespan=lifespan)


def get_agent(request: Request) -> StudyAgent:
    agent = request.app.state.agent
    if agent is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=request.app.state.agent_error)
    return agent


def _not_found(exc: Exception):
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc))


# --------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------
@app.get("/health")
def health(request: Request):
    return {
        "status": "ok",
        "llm_configured": request.app.state.agent is not None,
        "llm_model": config.GEMINI_MODEL if request.app.state.agent else None,
        "llm_fallback_models": config.GEMINI_FALLBACK_MODELS if request.app.state.agent else [],
        "agent_turn_budget_seconds": config.AGENT_TURN_BUDGET_SECONDS,
        "llm_message": request.app.state.agent_error,
        "database": str(get_db_path()),
        "time": datetime.now().isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
@app.get("/tasks", response_model=list[Task])
def list_tasks(status_filter: Optional[Literal["pending", "completed"]] = Query(None, alias="status")):
    return repository.list_tasks(status_filter)


@app.post("/tasks", response_model=Task, status_code=status.HTTP_201_CREATED)
def create_task(task: TaskCreate):
    created = repository.create_task(task)
    repository.log_event("task_added", f"'{created.title}' added via the task form.", task_id=created.id)
    return created


@app.get("/tasks/{task_id}", response_model=Task)
def get_task(task_id: int):
    try:
        return repository.get_task(task_id)
    except NotFoundError as exc:
        _not_found(exc)


@app.patch("/tasks/{task_id}", response_model=Task)
def patch_task(task_id: int, changes: TaskUpdate):
    try:
        task, descriptions = repository.update_task(task_id, changes)
    except NotFoundError as exc:
        _not_found(exc)
    if descriptions:
        repository.log_event("task_updated", f"'{task.title}': " + "; ".join(descriptions), task_id=task_id)
    return task


@app.post("/tasks/{task_id}/complete", response_model=Task)
def complete_task(task_id: int):
    return patch_task(task_id, TaskUpdate(status="completed"))


@app.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: int):
    try:
        title = repository.get_task(task_id).title
        repository.delete_task(task_id)
    except NotFoundError as exc:
        _not_found(exc)
    repository.log_event("task_deleted", f"'{title}' deleted.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# Preferences
# --------------------------------------------------------------------------
@app.get("/preferences", response_model=Preferences)
def get_preferences():
    return repository.get_preferences()


@app.put("/preferences", response_model=Preferences)
def put_preferences(prefs: Preferences):
    saved = repository.save_preferences(prefs)
    repository.log_event("preferences_updated",
                         f"Preferences saved: {saved.daily_study_hours:g}h/day, "
                         f"{saved.study_start_time:%H:%M}-{saved.study_end_time:%H:%M}.")
    return saved


# --------------------------------------------------------------------------
# Dashboard / priorities
# --------------------------------------------------------------------------
@app.get("/dashboard", response_model=DashboardStats)
def dashboard():
    tasks = repository.list_tasks()
    pending = [t for t in tasks if t.status == "pending"]
    est = sum(t.estimated_hours for t in tasks)
    approved = repository.get_latest_schedule("approved")
    today = date.today()
    return DashboardStats(
        total=len(tasks), pending=len(pending), completed=len(tasks) - len(pending),
        overdue=sum(t.is_overdue for t in tasks),
        completion_percent=round(100 * (len(tasks) - len(pending)) / len(tasks), 1) if tasks else 0.0,
        total_estimated_hours=round(est, 2),
        remaining_hours=round(sum(t.remaining_hours for t in pending), 2),
        upcoming=[t for t in pending if not t.is_overdue][:5],
        today_sessions=[e for e in approved.entries if e.date == today] if approved else [],
    )


@app.get("/priorities", response_model=list[PriorityBreakdown])
def priorities():
    """Deterministic priority ranking of pending tasks (no LLM involved)."""
    return rank_tasks(repository.list_tasks("pending"), repository.get_preferences(), datetime.now())


# --------------------------------------------------------------------------
# Schedules
# --------------------------------------------------------------------------
@app.post("/schedule/generate", response_model=AgentResponse)
def generate(req: ScheduleGenerateRequest, request: Request):
    """Ask the agent for a schedule. If Gemini is not configured, fall back to
    the deterministic scheduler (clearly marked llm_used=False)."""
    agent: Optional[StudyAgent] = request.app.state.agent
    if agent is not None:
        message = f"Create a study schedule for the next {req.days} days, starting today."
        if req.exclude_public_holidays:
            message += " Please keep Indian public holidays free (exclude them)."
        if req.instructions.strip():
            message += f" Additional instructions: {req.instructions.strip()}"
        return _run_agent(lambda: agent.run(message, req.thread_id))

    # ---- Fallback without LLM: same scheduler + validator, no agent loop ----
    now = datetime.now()
    excluded = []
    if req.exclude_public_holidays:
        info = get_holidays(now.date(), now.date() + timedelta(days=req.days - 1))
        excluded = [date.fromisoformat(h["date"]) for h in info["holidays"]]
    tasks, prefs = repository.list_tasks(), repository.get_preferences()
    schedule = generate_schedule(tasks, prefs, now, days=req.days, excluded_dates=excluded)
    schedule.changes = describe_changes(repository.get_latest_schedule("approved"), schedule)
    schedule.thread_id = req.thread_id
    saved = repository.save_schedule(schedule)
    errors = validate_schedule(saved, tasks, prefs, now)
    repository.update_schedule_validation(saved.id, not errors, errors)
    saved = repository.get_schedule(saved.id)
    return AgentResponse(
        thread_id=req.thread_id, llm_used=False,
        status="awaiting_approval" if not errors else "completed",
        reply=("Gemini is not configured, so this schedule was produced by the deterministic scheduler "
               "only (no LLM reasoning or explanation). " + (request.app.state.agent_error or "")),
        proposed_schedule=saved,
    )


@app.post("/schedule/approve", response_model=AgentResponse)
def approve(req: ScheduleApproveRequest, request: Request):
    """Approve/reject a proposal. If the agent graph on this thread is paused at
    the human_approval node, the decision RESUMES the graph (LangGraph interrupt)."""
    agent: Optional[StudyAgent] = request.app.state.agent
    if req.thread_id and agent is not None:
        pending = agent.pending_approval(req.thread_id)
        if pending is not None and (req.schedule_id is None or req.schedule_id == pending):
            try:
                return _run_agent(lambda: agent.resume(req.thread_id, req.approved, req.feedback))
            except NoPendingApprovalError as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))
    if req.schedule_id is None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail=f"No schedule is waiting for approval on thread '{req.thread_id}'")
    try:
        schedule = repository.get_schedule(req.schedule_id)
        if schedule.status != "proposed":
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail=f"Schedule {req.schedule_id} is '{schedule.status}', not 'proposed'")
        schedule = repository.set_schedule_status(req.schedule_id, "approved" if req.approved else "rejected")
    except NotFoundError as exc:
        _not_found(exc)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    repository.log_event(f"schedule_{schedule.status}", f"Schedule #{schedule.id} {schedule.status} (direct).")
    return AgentResponse(thread_id=req.thread_id or "direct", status="completed", llm_used=False,
                         reply=f"Schedule #{schedule.id} {schedule.status}.", proposed_schedule=schedule)


@app.get("/schedule/current")
def current_schedule():
    approved = repository.get_latest_schedule("approved")
    proposed = repository.get_latest_schedule("proposed")
    return {"approved": approved.model_dump(mode="json") if approved else None,
            "proposed": proposed.model_dump(mode="json") if proposed else None}


@app.get("/schedules", response_model=list[StudySchedule])
def schedules(limit: int = Query(20, ge=1, le=100)):
    return repository.list_schedules(limit)


@app.patch("/schedule/entries/{entry_id}", response_model=ScheduleEntry)
def update_entry(entry_id: int, body: EntryStatusUpdate):
    """Mark a study session completed / missed / pending."""
    try:
        entry = repository.update_entry_status(entry_id, body.status)
    except NotFoundError as exc:
        _not_found(exc)
    repository.log_event("session_" + body.status,
                         f"Session {entry.date} {entry.start_time:%H:%M} '{entry.task_title}' marked {body.status}.",
                         task_id=entry.task_id)
    return entry


# --------------------------------------------------------------------------
# Agent
# --------------------------------------------------------------------------
def _run_agent(fn):
    """Run an agent call and turn LLM failures into clear HTTP errors."""
    try:
        return fn()
    except (HTTPException, NoPendingApprovalError):
        raise
    except ThreadBusyError as exc:  # same conversation already being processed
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc))
    except LLMUnavailableError as exc:  # quota exhausted / overloaded on every model
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"{exc}. Try again later or set other models in GEMINI_FALLBACK_MODELS.")
    except Exception as exc:
        log.exception("Agent run failed")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY,
                            detail=f"Agent/LLM error: {type(exc).__name__}: {str(exc)[:300]}")


@app.post("/agent/run", response_model=AgentResponse)
def agent_run(req: AgentRunRequest, agent: StudyAgent = Depends(get_agent)):
    return _run_agent(lambda: agent.run(req.message, req.thread_id))


@app.get("/agent/history/{thread_id}", response_model=list[ChatMessage])
def agent_history(thread_id: str, agent: StudyAgent = Depends(get_agent)):
    return agent.history(thread_id)


@app.get("/agent/pending/{thread_id}")
def agent_pending(thread_id: str, agent: StudyAgent = Depends(get_agent)):
    schedule_id = agent.pending_approval(thread_id)
    return {"thread_id": thread_id, "awaiting_approval": schedule_id is not None, "schedule_id": schedule_id}


@app.get("/agent/graph")
def agent_graph(agent: StudyAgent = Depends(get_agent)):
    """Mermaid source of the compiled LangGraph (paste into mermaid.live)."""
    return {"mermaid": agent.graph.get_graph().draw_mermaid()}


# --------------------------------------------------------------------------
# Memory / external data
# --------------------------------------------------------------------------
@app.get("/events", response_model=list[PlanningEvent])
def events(limit: int = Query(20, ge=1, le=200)):
    return repository.recent_events(limit)


@app.get("/holidays")
def holidays(start: date, end: date):
    if end < start or (end - start).days > 366:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid date range")
    return get_holidays(start, end)


# --------------------------------------------------------------------------
# Background jobs (used by the Streamlit UI for long agent requests)
# --------------------------------------------------------------------------
# Each *_async endpoint starts the SAME function as its synchronous twin in a
# worker thread and returns a job id at once (HTTP 202). The UI then polls
# GET /jobs/{job_id}. See backend/jobs.py for why.
def _submit(request: Request, kind: str, thread_id: Optional[str], fn) -> dict:
    try:
        job = request.app.state.jobs.submit(kind, thread_id, fn)
    except JobConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail={"message": str(exc), "job_id": exc.job.id})
    return job.to_dict()


@app.post("/agent/run/async", status_code=status.HTTP_202_ACCEPTED)
def agent_run_async(req: AgentRunRequest, request: Request, agent: StudyAgent = Depends(get_agent)):
    return _submit(request, "agent_run", req.thread_id, lambda: agent_run(req, agent))


@app.post("/schedule/generate/async", status_code=status.HTTP_202_ACCEPTED)
def generate_async(req: ScheduleGenerateRequest, request: Request):
    return _submit(request, "schedule_generate", req.thread_id, lambda: generate(req, request))


@app.post("/schedule/approve/async", status_code=status.HTTP_202_ACCEPTED)
def approve_async(req: ScheduleApproveRequest, request: Request):
    return _submit(request, "schedule_approve", req.thread_id, lambda: approve(req, request))


@app.get("/jobs/{job_id}")
def job_status(job_id: str, request: Request):
    job = request.app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            detail=f"Job {job_id} not found (it may have finished before a backend restart)")
    return job.to_dict()


@app.get("/agent/threads")
def agent_threads(request: Request, limit: int = Query(30, ge=1, le=100),
                  agent: StudyAgent = Depends(get_agent)):
    """Saved conversation threads (from the LangGraph checkpointer), newest first."""
    threads = agent.list_threads(limit)
    for t in threads:
        running = request.app.state.jobs.running_for(t["thread_id"])
        t["running_job_id"] = running.id if running else None
    return threads
