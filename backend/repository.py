"""Data-access functions (the only module that writes SQL for tasks/schedules).

Both the FastAPI endpoints and the agent's tools call these functions, so the
agent always works with the real data stored in SQLite.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time
from typing import Optional

from backend.database import get_connection, now_iso
from backend.models import (
    AtRiskTask,
    PlanningEvent,
    Preferences,
    ScheduleEntry,
    StudySchedule,
    Task,
    TaskCreate,
    TaskUpdate,
)


class NotFoundError(LookupError):
    """Raised when a task or schedule id does not exist."""


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
def _row_to_task(row, now: Optional[datetime] = None) -> Task:
    now = now or datetime.now()
    deadline = datetime.fromisoformat(row["deadline"])
    hours_left = (deadline - now).total_seconds() / 3600
    return Task(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        task_type=row["task_type"],
        deadline=deadline,
        estimated_hours=row["estimated_hours"],
        remaining_hours=row["remaining_hours"],
        importance=row["importance"],
        difficulty=row["difficulty"],
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        completed_at=datetime.fromisoformat(row["completed_at"]) if row["completed_at"] else None,
        is_overdue=row["status"] == "pending" and hours_left < 0,
        hours_until_deadline=round(hours_left, 1),
    )


def list_tasks(status: Optional[str] = None) -> list[Task]:
    sql = "SELECT * FROM tasks"
    params: tuple = ()
    if status in ("pending", "completed"):
        sql += " WHERE status = ?"
        params = (status,)
    sql += " ORDER BY deadline ASC"
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_task(r) for r in rows]


def get_task(task_id: int) -> Task:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Task {task_id} does not exist")
    return _row_to_task(row)


def create_task(data: TaskCreate) -> Task:
    ts = now_iso()
    remaining = data.remaining_hours if data.remaining_hours is not None else data.estimated_hours
    with get_connection() as conn:
        cur = conn.execute(
            """INSERT INTO tasks (title, description, task_type, deadline, estimated_hours,
                   remaining_hours, importance, difficulty, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (data.title, data.description, data.task_type,
             data.deadline.replace(microsecond=0).isoformat(), data.estimated_hours,
             remaining, data.importance, data.difficulty, ts, ts),
        )
        task_id = cur.lastrowid
    return get_task(task_id)


def update_task(task_id: int, changes: TaskUpdate) -> tuple[Task, list[str]]:
    """Apply a partial update. Returns the updated task and a list of
    human-readable change descriptions (used for explanations)."""
    current = get_task(task_id)
    fields = changes.model_dump(exclude_unset=True, exclude_none=True)
    if not fields:
        return current, []

    descriptions = []
    for key, new in fields.items():
        old = getattr(current, key)
        if old != new:
            descriptions.append(f"{key}: {_fmt(old)} -> {_fmt(new)}")

    # Keep status / completed_at / remaining_hours consistent.
    if fields.get("status") == "completed":
        fields["completed_at"] = now_iso()
        fields["remaining_hours"] = 0.0
    elif fields.get("status") == "pending" and current.status == "completed":
        fields["completed_at"] = None
        if "remaining_hours" not in fields:
            fields["remaining_hours"] = fields.get("estimated_hours", current.estimated_hours)
    if "deadline" in fields:
        fields["deadline"] = fields["deadline"].replace(microsecond=0).isoformat()
    fields["updated_at"] = now_iso()

    assignments = ", ".join(f"{k} = ?" for k in fields)
    with get_connection() as conn:
        conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*fields.values(), task_id))
    return get_task(task_id), descriptions


def delete_task(task_id: int) -> None:
    get_task(task_id)  # raises NotFoundError if missing
    with get_connection() as conn:
        conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))


def _fmt(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%a %d %b %Y %H:%M")
    return str(value)


# --------------------------------------------------------------------------
# Preferences
# --------------------------------------------------------------------------
def get_preferences() -> Preferences:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM preferences WHERE id = 1").fetchone()
    if row is None:
        return Preferences()
    return Preferences(
        daily_study_hours=row["daily_study_hours"],
        study_start_time=time.fromisoformat(row["study_start_time"]),
        study_end_time=time.fromisoformat(row["study_end_time"]),
        study_days=json.loads(row["study_days"]),
        session_minutes=row["session_minutes"],
        break_minutes=row["break_minutes"],
        unavailable_dates=[date.fromisoformat(d) for d in json.loads(row["unavailable_dates"])],
    )


def save_preferences(prefs: Preferences) -> Preferences:
    values = (
        prefs.daily_study_hours,
        prefs.study_start_time.strftime("%H:%M"),
        prefs.study_end_time.strftime("%H:%M"),
        json.dumps(prefs.study_days),
        prefs.session_minutes,
        prefs.break_minutes,
        json.dumps(sorted(d.isoformat() for d in prefs.unavailable_dates)),
        now_iso(),
    )
    with get_connection() as conn:
        conn.execute(
            """INSERT INTO preferences (id, daily_study_hours, study_start_time, study_end_time,
                   study_days, session_minutes, break_minutes, unavailable_dates, updated_at)
               VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   daily_study_hours = excluded.daily_study_hours,
                   study_start_time = excluded.study_start_time,
                   study_end_time = excluded.study_end_time,
                   study_days = excluded.study_days,
                   session_minutes = excluded.session_minutes,
                   break_minutes = excluded.break_minutes,
                   unavailable_dates = excluded.unavailable_dates,
                   updated_at = excluded.updated_at""",
            values,
        )
    return get_preferences()


# --------------------------------------------------------------------------
# Schedules
# --------------------------------------------------------------------------
def save_schedule(schedule: StudySchedule) -> StudySchedule:
    """Persist a newly proposed schedule. Older 'proposed' schedules are
    marked 'superseded' so only one proposal is open at a time."""
    details = {
        "at_risk": [a.model_dump(mode="json") for a in schedule.at_risk],
        "notes": schedule.notes,
        "changes": schedule.changes,
        "validation_errors": schedule.validation_errors,
        "excluded_dates": [d.isoformat() for d in schedule.excluded_dates],
    }
    with get_connection() as conn:
        conn.execute(
            "UPDATE schedules SET status = 'superseded', decided_at = ? WHERE status = 'proposed'",
            (now_iso(),),
        )
        cur = conn.execute(
            """INSERT INTO schedules (created_at, status, thread_id, start_date, end_date,
                   validation_passed, details) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (now_iso(), schedule.status, schedule.thread_id, schedule.start_date.isoformat(),
             schedule.end_date.isoformat(), int(schedule.validation_passed), json.dumps(details)),
        )
        schedule_id = cur.lastrowid
        for e in schedule.entries:
            conn.execute(
                """INSERT INTO schedule_entries (schedule_id, task_id, date, start_time, end_time,
                       duration_minutes, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (schedule_id, e.task_id, e.date.isoformat(), e.start_time.strftime("%H:%M"),
                 e.end_time.strftime("%H:%M"), e.duration_minutes, e.reason, e.status),
            )
    return get_schedule(schedule_id)


def update_schedule_validation(schedule_id: int, passed: bool, errors: list[str]) -> None:
    with get_connection() as conn:
        row = conn.execute("SELECT details FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Schedule {schedule_id} does not exist")
        details = json.loads(row["details"])
        details["validation_errors"] = errors
        status_sql = "" if passed else ", status = 'invalid'"
        conn.execute(
            f"UPDATE schedules SET validation_passed = ?, details = ?{status_sql} WHERE id = ?",
            (int(passed), json.dumps(details), schedule_id),
        )


def set_schedule_status(schedule_id: int, status: str) -> StudySchedule:
    """Approve or reject a schedule. Approving supersedes the previous approved one."""
    schedule = get_schedule(schedule_id)
    if status == "approved" and not schedule.validation_passed:
        raise ValueError("Only schedules that passed validation can be approved")
    with get_connection() as conn:
        if status == "approved":
            conn.execute(
                "UPDATE schedules SET status = 'superseded' WHERE status = 'approved' AND id != ?",
                (schedule_id,),
            )
        conn.execute(
            "UPDATE schedules SET status = ?, decided_at = ? WHERE id = ?",
            (status, now_iso(), schedule_id),
        )
    return get_schedule(schedule_id)


def _row_to_schedule(row, entries) -> StudySchedule:
    details = json.loads(row["details"] or "{}")
    return StudySchedule(
        id=row["id"],
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
        start_date=date.fromisoformat(row["start_date"]),
        end_date=date.fromisoformat(row["end_date"]),
        thread_id=row["thread_id"],
        validation_passed=bool(row["validation_passed"]),
        validation_errors=details.get("validation_errors", []),
        at_risk=[AtRiskTask(**a) for a in details.get("at_risk", [])],
        notes=details.get("notes", []),
        changes=details.get("changes", []),
        excluded_dates=[date.fromisoformat(d) for d in details.get("excluded_dates", [])],
        entries=[
            ScheduleEntry(
                id=e["id"], task_id=e["task_id"], task_title=e["title"] or f"Task {e['task_id']}",
                date=date.fromisoformat(e["date"]),
                start_time=time.fromisoformat(e["start_time"]),
                end_time=time.fromisoformat(e["end_time"]),
                duration_minutes=e["duration_minutes"], reason=e["reason"], status=e["status"],
            )
            for e in entries
        ],
    )


def get_schedule(schedule_id: int) -> StudySchedule:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Schedule {schedule_id} does not exist")
        entries = conn.execute(
            """SELECT e.*, t.title FROM schedule_entries e LEFT JOIN tasks t ON t.id = e.task_id
               WHERE e.schedule_id = ? ORDER BY e.date, e.start_time""",
            (schedule_id,),
        ).fetchall()
    return _row_to_schedule(row, entries)


def get_latest_schedule(status: str) -> Optional[StudySchedule]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id FROM schedules WHERE status = ? ORDER BY id DESC LIMIT 1", (status,)
        ).fetchone()
    return get_schedule(row["id"]) if row else None


def list_schedules(limit: int = 20) -> list[StudySchedule]:
    with get_connection() as conn:
        rows = conn.execute("SELECT id FROM schedules ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [get_schedule(r["id"]) for r in rows]


def update_entry_status(entry_id: int, status: str) -> ScheduleEntry:
    """Mark a study session done/missed. Completing a session reduces the
    task's remaining effort; undoing it adds the time back."""
    with get_connection() as conn:
        row = conn.execute(
            """SELECT e.*, t.title, t.remaining_hours FROM schedule_entries e
               JOIN tasks t ON t.id = e.task_id WHERE e.id = ?""",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Schedule entry {entry_id} does not exist")
        hours = row["duration_minutes"] / 60
        if status == "completed" and row["status"] != "completed":
            conn.execute(
                "UPDATE tasks SET remaining_hours = MAX(0, remaining_hours - ?), updated_at = ? WHERE id = ?",
                (hours, now_iso(), row["task_id"]),
            )
        elif status != "completed" and row["status"] == "completed":
            conn.execute(
                "UPDATE tasks SET remaining_hours = remaining_hours + ?, updated_at = ? WHERE id = ?",
                (hours, now_iso(), row["task_id"]),
            )
        conn.execute(
            "UPDATE schedule_entries SET status = ?, completed_at = ? WHERE id = ?",
            (status, now_iso() if status == "completed" else None, entry_id),
        )
    return ScheduleEntry(
        id=entry_id, task_id=row["task_id"], task_title=row["title"],
        date=date.fromisoformat(row["date"]), start_time=time.fromisoformat(row["start_time"]),
        end_time=time.fromisoformat(row["end_time"]), duration_minutes=row["duration_minutes"],
        reason=row["reason"], status=status,
    )


# --------------------------------------------------------------------------
# Planning events (persistent memory of changes)
# --------------------------------------------------------------------------
def log_event(event_type: str, details: str, task_id: Optional[int] = None,
              thread_id: Optional[str] = None) -> None:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO planning_events (created_at, thread_id, event_type, task_id, details) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), thread_id, event_type, task_id, details),
        )


def recent_events(limit: int = 10) -> list[PlanningEvent]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM planning_events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [
        PlanningEvent(
            id=r["id"], created_at=datetime.fromisoformat(r["created_at"]), thread_id=r["thread_id"],
            event_type=r["event_type"], task_id=r["task_id"], details=r["details"],
        )
        for r in rows
    ]
