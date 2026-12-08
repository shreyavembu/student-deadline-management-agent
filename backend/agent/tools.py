"""LangChain tools the agent can call.

Each tool:
  * has a Pydantic `args_schema`, so LangChain sends a typed JSON schema to
    Gemini (function calling) and validates the arguments the model proposes;
  * calls the real repository / scheduler code (SQLite is the source of truth);
  * returns a JSON string that is sent back to the model as a ToolMessage.

The model only *proposes* a tool call. The graph's `execute_tools` node
(graph.py) validates and runs it, catching errors so the model can recover.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field, field_validator

from backend import repository
from backend.holidays import get_holidays
from backend.models import TaskCreate, TaskUpdate
from backend.priority import rank_tasks
from backend.scheduler import describe_changes, generate_schedule


def _dump(data) -> str:
    return json.dumps(data, default=str, ensure_ascii=False)


def _thread(config: Optional[RunnableConfig]) -> Optional[str]:
    return (config or {}).get("configurable", {}).get("thread_id")


def _task_summary(t) -> dict:
    return {
        "id": t.id, "title": t.title, "type": t.task_type, "status": t.status,
        "deadline": t.deadline.strftime("%Y-%m-%dT%H:%M"),
        "deadline_readable": t.deadline.strftime("%a %d %b %Y %H:%M"),
        "estimated_hours": t.estimated_hours, "remaining_hours": t.remaining_hours,
        "importance": t.importance, "difficulty": t.difficulty,
        "is_overdue": t.is_overdue, "hours_until_deadline": t.hours_until_deadline,
        "description": t.description,
    }


def _parse_iso_datetime(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError("deadline must be ISO format YYYY-MM-DDTHH:MM (or YYYY-MM-DD)") from exc
    if len(value.strip()) == 10:  # date only -> end of day
        dt = dt.replace(hour=23, minute=59)
    return dt.isoformat()


# --------------------------------------------------------------------------
# 1. get_student_tasks
# --------------------------------------------------------------------------
class GetTasksArgs(BaseModel):
    status: Literal["pending", "completed", "all"] = Field(
        "pending", description="Which tasks to return.")


@tool("get_student_tasks", args_schema=GetTasksArgs)
def get_student_tasks(status: str = "pending") -> str:
    """Retrieve the student's academic tasks from the database, sorted by deadline.
    Use this to see current deadlines, remaining effort and overdue status."""
    tasks = repository.list_tasks(None if status == "all" else status)
    return _dump({"count": len(tasks), "tasks": [_task_summary(t) for t in tasks]})


# --------------------------------------------------------------------------
# 2. calculate_task_priority
# --------------------------------------------------------------------------
class PriorityArgs(BaseModel):
    task_ids: Optional[list[int]] = Field(
        None, description="Optional task ids to score. Omit to rank all pending tasks.")


@tool("calculate_task_priority", args_schema=PriorityArgs)
def calculate_task_priority(task_ids: Optional[list[int]] = None) -> str:
    """Calculate transparent priority scores (0-100) for pending tasks using deadline urgency,
    workload pressure, importance and difficulty. Returns tasks ranked highest first with a
    factor breakdown that explains each score."""
    tasks = repository.list_tasks("pending")
    if task_ids:
        unknown = set(task_ids) - {t.id for t in tasks}
        if unknown:
            raise ValueError(f"No pending task with id(s) {sorted(unknown)}")
        tasks = [t for t in tasks if t.id in set(task_ids)]
    ranked = rank_tasks(tasks, repository.get_preferences(), datetime.now())
    return _dump({
        "method": "score = 100 x (0.40 urgency + 0.25 workload_pressure + 0.20 importance + 0.15 difficulty)",
        "ranking": [p.model_dump() for p in ranked],
    })


# --------------------------------------------------------------------------
# 3. create_study_schedule
# --------------------------------------------------------------------------
class ScheduleArgs(BaseModel):
    days: int = Field(7, ge=1, le=21, description="Number of days to plan, starting today.")
    task_ids: Optional[list[int]] = Field(
        None, description="Optional subset of task ids. Omit to plan all pending tasks (recommended).")
    exclude_public_holidays: bool = Field(
        False, description="If true, Indian public holidays in the period are left free.")


@tool("create_study_schedule", args_schema=ScheduleArgs)
def create_study_schedule(days: int = 7, task_ids: Optional[list[int]] = None,
                          exclude_public_holidays: bool = False,
                          config: RunnableConfig = None) -> str:
    """Generate a day-by-day study schedule from the stored pending tasks and the student's
    preferences. Respects deadlines, daily study hours, the study window, breaks and session length.
    The schedule is saved as a PROPOSAL that the student must approve. Returns the schedule,
    tasks at risk of missing deadlines, and what changed compared with the current schedule."""
    now = datetime.now()
    prefs = repository.get_preferences()
    tasks = repository.list_tasks("pending")
    if task_ids:
        unknown = set(task_ids) - {t.id for t in tasks}
        if unknown:
            raise ValueError(f"No pending task with id(s) {sorted(unknown)}")

    excluded, holiday_info = [], None
    if exclude_public_holidays:
        holiday_info = get_holidays(now.date(), now.date() + timedelta(days=days - 1))
        excluded = [date.fromisoformat(h["date"]) for h in holiday_info["holidays"]]

    schedule = generate_schedule(tasks, prefs, now, days=days, excluded_dates=excluded, task_ids=task_ids)
    previous = repository.get_latest_schedule("approved")
    schedule.changes = describe_changes(previous, schedule)
    schedule.thread_id = _thread(config)
    if holiday_info and holiday_info.get("error"):
        schedule.notes.append(holiday_info["error"])
    saved = repository.save_schedule(schedule)
    repository.log_event("schedule_proposed",
                         f"Schedule #{saved.id} proposed: {len(saved.entries)} sessions, "
                         f"{saved.total_hours}h, {len(saved.at_risk)} task(s) at risk.",
                         thread_id=_thread(config))

    return _dump({
        "schedule_id": saved.id,
        "status": "proposed (awaiting validation and student approval)",
        "period": f"{saved.start_date} to {saved.end_date}",
        "total_hours": saved.total_hours,
        "sessions": [
            {"date": e.date.strftime("%a %Y-%m-%d"), "start": e.start_time.strftime("%H:%M"),
             "end": e.end_time.strftime("%H:%M"), "task_id": e.task_id, "task": e.task_title,
             "minutes": e.duration_minutes, "reason": e.reason}
            for e in saved.entries
        ],
        "at_risk": [a.model_dump() for a in saved.at_risk],
        "notes": saved.notes,
        "changes": saved.changes,
    })


# --------------------------------------------------------------------------
# 4. update_task
# --------------------------------------------------------------------------
class UpdateTaskArgs(BaseModel):
    task_id: int = Field(..., description="Id of the task to change.")
    title: Optional[str] = None
    description: Optional[str] = None
    task_type: Optional[Literal["Assignment", "Examination", "Presentation", "Other"]] = None
    deadline: Optional[str] = Field(None, description="New deadline, ISO format YYYY-MM-DDTHH:MM.")
    estimated_hours: Optional[float] = Field(None, gt=0, le=200)
    remaining_hours: Optional[float] = Field(
        None, ge=0, le=200,
        description="Hours of work still left (absolute). 'I need another 3 hours' -> remaining_hours=3.")
    add_hours: Optional[float] = Field(
        None, gt=0, le=100,
        description="ONLY when the student explicitly says the task needs this many hours MORE than "
                    "currently remaining. Do not use for 'I need another N hours'.")
    importance: Optional[Literal["Low", "Medium", "High"]] = None
    difficulty: Optional[Literal["Easy", "Medium", "Hard"]] = None

    @field_validator("deadline")
    @classmethod
    def _check_deadline(cls, v):
        return _parse_iso_datetime(v)


@tool("update_task", args_schema=UpdateTaskArgs)
def update_task(task_id: int, title: Optional[str] = None, description: Optional[str] = None,
                task_type: Optional[str] = None, deadline: Optional[str] = None,
                estimated_hours: Optional[float] = None, remaining_hours: Optional[float] = None,
                add_hours: Optional[float] = None, importance: Optional[str] = None,
                difficulty: Optional[str] = None, config: RunnableConfig = None) -> str:
    """Update an existing task in the database: deadline, remaining effort, estimate, importance,
    difficulty, title or description. Use it when a deadline moves or the student needs more time."""
    current = repository.get_task(task_id)
    if remaining_hours is not None and add_hours is not None:
        raise ValueError("Use either remaining_hours or add_hours, not both")
    if add_hours is not None:
        remaining_hours = round(current.remaining_hours + add_hours, 2)
    changes = TaskUpdate(
        title=title, description=description, task_type=task_type,
        deadline=datetime.fromisoformat(deadline) if deadline else None,
        estimated_hours=estimated_hours, remaining_hours=remaining_hours,
        importance=importance, difficulty=difficulty,
    )
    # If more work remains than the original estimate, grow the estimate too
    # so progress percentages stay meaningful.
    if remaining_hours is not None and remaining_hours > (estimated_hours or current.estimated_hours):
        changes.estimated_hours = remaining_hours
    # Unfinished work on a completed task re-opens it.
    if remaining_hours and current.status == "completed":
        changes.status = "pending"
    updated, descriptions = repository.update_task(task_id, changes)
    if descriptions:
        repository.log_event("task_updated", f"'{updated.title}': " + "; ".join(descriptions),
                             task_id=task_id, thread_id=_thread(config))
    return _dump({"updated": True, "changes": descriptions or ["no fields changed"],
                  "task": _task_summary(updated)})


# --------------------------------------------------------------------------
# 5. mark_task_completed
# --------------------------------------------------------------------------
class CompleteTaskArgs(BaseModel):
    task_id: int = Field(..., description="Id of the finished task.")


@tool("mark_task_completed", args_schema=CompleteTaskArgs)
def mark_task_completed(task_id: int, config: RunnableConfig = None) -> str:
    """Mark a task as completed in the database (sets remaining effort to 0)."""
    task, _ = repository.update_task(task_id, TaskUpdate(status="completed"))
    repository.log_event("task_completed", f"'{task.title}' marked completed.",
                         task_id=task_id, thread_id=_thread(config))
    return _dump({"completed": True, "task": _task_summary(task)})


# --------------------------------------------------------------------------
# 6. retrieve_student_preferences
# --------------------------------------------------------------------------
class NoArgs(BaseModel):
    pass


@tool("retrieve_student_preferences", args_schema=NoArgs)
def retrieve_student_preferences() -> str:
    """Retrieve the student's stored study preferences: daily study hours, study window,
    study days, session length, break length and unavailable dates."""
    return _dump(repository.get_preferences().model_dump(mode="json"))


# --------------------------------------------------------------------------
# 7. check_public_holidays (external, read-only REST call)
# --------------------------------------------------------------------------
class HolidayArgs(BaseModel):
    start_date: str = Field(..., description="First date, YYYY-MM-DD.")
    end_date: str = Field(..., description="Last date, YYYY-MM-DD.")

    @field_validator("start_date", "end_date")
    @classmethod
    def _iso(cls, v: str) -> str:
        date.fromisoformat(v)
        return v


@tool("check_public_holidays", args_schema=HolidayArgs)
def check_public_holidays(start_date: str, end_date: str) -> str:
    """Check Indian public holidays between two dates using an external read-only holiday API.
    Useful for spotting days when the college is closed or the student may be busy."""
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if end < start:
        raise ValueError("end_date must not be before start_date")
    if (end - start).days > 366:
        raise ValueError("Date range too long (max one year)")
    return _dump(get_holidays(start, end))


# --------------------------------------------------------------------------
# Extra tools needed by the conversational scenarios
# --------------------------------------------------------------------------
class AddTaskArgs(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    deadline: str = Field(..., description="Deadline stated by the student, ISO YYYY-MM-DDTHH:MM.")
    task_type: Literal["Assignment", "Examination", "Presentation", "Other"] = "Assignment"
    estimated_hours: float = Field(3.0, gt=0, le=200)
    importance: Literal["Low", "Medium", "High"] = "Medium"
    difficulty: Literal["Easy", "Medium", "Hard"] = "Medium"
    description: str = ""

    @field_validator("deadline")
    @classmethod
    def _check_deadline(cls, v):
        return _parse_iso_datetime(v)


@tool("add_task", args_schema=AddTaskArgs)
def add_task(title: str, deadline: str, task_type: str = "Assignment", estimated_hours: float = 3.0,
             importance: str = "Medium", difficulty: str = "Medium", description: str = "",
             config: RunnableConfig = None) -> str:
    """Add a new academic task (assignment, examination, presentation or other) to the database."""
    task = repository.create_task(TaskCreate(
        title=title, description=description, task_type=task_type,
        deadline=datetime.fromisoformat(deadline), estimated_hours=estimated_hours,
        importance=importance, difficulty=difficulty,
    ))
    repository.log_event("task_added", f"'{task.title}' added, due {task.deadline:%a %d %b %H:%M}.",
                         task_id=task.id, thread_id=_thread(config))
    return _dump({"created": True, "task": _task_summary(task)})


@tool("get_current_schedule", args_schema=NoArgs)
def get_current_schedule() -> str:
    """Retrieve the currently approved study schedule (and any open proposal), including which
    sessions were completed and which past sessions were missed."""
    now = datetime.now()

    def describe(s):
        if s is None:
            return None
        sessions = []
        for e in s.entries:
            end = datetime.combine(e.date, e.end_time)
            status = "missed" if e.status == "pending" and end < now else e.status
            sessions.append({"entry_id": e.id, "date": str(e.date), "start": e.start_time.strftime("%H:%M"),
                             "end": e.end_time.strftime("%H:%M"), "task_id": e.task_id,
                             "task": e.task_title, "minutes": e.duration_minutes, "status": status})
        return {"schedule_id": s.id, "status": s.status, "period": f"{s.start_date} to {s.end_date}",
                "sessions": sessions, "at_risk": [a.title for a in s.at_risk]}

    return _dump({"approved": describe(repository.get_latest_schedule("approved")),
                  "open_proposal": describe(repository.get_latest_schedule("proposed"))})


@tool("get_workload_progress", args_schema=NoArgs)
def get_workload_progress() -> str:
    """Summarise workload progress: tasks completed vs pending, hours done vs remaining, overdue tasks."""
    tasks = repository.list_tasks()
    done = [t for t in tasks if t.status == "completed"]
    est = sum(t.estimated_hours for t in tasks)
    remaining = sum(t.remaining_hours for t in tasks if t.status == "pending")
    return _dump({
        "total_tasks": len(tasks), "completed_tasks": len(done),
        "pending_tasks": len(tasks) - len(done),
        "overdue_tasks": [t.title for t in tasks if t.is_overdue],
        "task_completion_percent": round(100 * len(done) / len(tasks), 1) if tasks else 0.0,
        "estimated_hours_total": round(est, 2),
        "hours_remaining": round(remaining, 2),
        "effort_completion_percent": round(100 * (est - remaining) / est, 1) if est else 0.0,
    })


# The complete toolbox given to the model (bind_tools) and to execute_tools.
ALL_TOOLS = [
    get_student_tasks,
    calculate_task_priority,
    create_study_schedule,
    update_task,
    mark_task_completed,
    retrieve_student_preferences,
    check_public_holidays,
    add_task,
    get_current_schedule,
    get_workload_progress,
]
TOOLS_BY_NAME = {t.name: t for t in ALL_TOOLS}
