"""Pydantic data models.

These models are used in three places:
  1. FastAPI request/response validation.
  2. Structured data passed between the scheduler, the validator and the tools.
  3. Structured LLM output (RequestAnalysis).
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TaskType = Literal["Assignment", "Examination", "Presentation", "Other"]
Level = Literal["Low", "Medium", "High"]
Difficulty = Literal["Easy", "Medium", "Hard"]
TaskStatus = Literal["pending", "completed"]
ScheduleStatus = Literal["proposed", "approved", "rejected", "superseded", "invalid"]
EntryStatus = Literal["pending", "completed", "missed"]

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# --------------------------------------------------------------------------
# Tasks
# --------------------------------------------------------------------------
class TaskBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field("", max_length=2000)
    task_type: TaskType = "Assignment"
    deadline: datetime
    estimated_hours: float = Field(..., gt=0, le=200)
    importance: Level = "Medium"
    difficulty: Difficulty = "Medium"


class TaskCreate(TaskBase):
    # Remaining effort defaults to the full estimate for a new task.
    remaining_hours: Optional[float] = Field(None, ge=0, le=200)


class TaskUpdate(BaseModel):
    """All fields optional: only the fields that are sent are changed (PATCH)."""

    title: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=2000)
    task_type: Optional[TaskType] = None
    deadline: Optional[datetime] = None
    estimated_hours: Optional[float] = Field(None, gt=0, le=200)
    remaining_hours: Optional[float] = Field(None, ge=0, le=200)
    importance: Optional[Level] = None
    difficulty: Optional[Difficulty] = None
    status: Optional[TaskStatus] = None


class Task(TaskBase):
    id: int
    remaining_hours: float
    status: TaskStatus
    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime] = None
    # Derived (not stored) fields, filled in by the repository.
    is_overdue: bool = False
    hours_until_deadline: float = 0.0


# --------------------------------------------------------------------------
# Preferences
# --------------------------------------------------------------------------
class Preferences(BaseModel):
    daily_study_hours: float = Field(4.0, gt=0, le=16)
    study_start_time: time = time(17, 0)
    study_end_time: time = time(22, 0)
    study_days: list[str] = Field(default_factory=lambda: list(WEEKDAYS))
    session_minutes: int = Field(60, ge=15, le=240)
    break_minutes: int = Field(10, ge=0, le=120)
    unavailable_dates: list[date] = Field(default_factory=list)

    @field_validator("study_days")
    @classmethod
    def _valid_days(cls, days: list[str]) -> list[str]:
        cleaned = [d.strip().capitalize() for d in days]
        bad = [d for d in cleaned if d not in WEEKDAYS]
        if bad:
            raise ValueError(f"Unknown weekday(s): {bad}")
        if not cleaned:
            raise ValueError("At least one study day is required")
        # Keep calendar order and remove duplicates.
        return [d for d in WEEKDAYS if d in cleaned]

    @model_validator(mode="after")
    def _window_is_valid(self) -> "Preferences":
        if self.study_end_time <= self.study_start_time:
            raise ValueError("study_end_time must be after study_start_time")
        return self


# --------------------------------------------------------------------------
# Priority
# --------------------------------------------------------------------------
class PriorityBreakdown(BaseModel):
    task_id: int
    title: str
    score: float  # 0-100
    level: Literal["Critical", "High", "Medium", "Low"]
    urgency: float  # 0-1, from time remaining
    workload_pressure: float  # 0-1, remaining effort vs available study time
    importance: float  # 0-1
    difficulty: float  # 0-1
    is_overdue: bool
    days_until_deadline: float
    remaining_hours: float
    available_hours_before_deadline: float
    explanation: str


# --------------------------------------------------------------------------
# Schedules
# --------------------------------------------------------------------------
class ScheduleEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    task_id: int
    task_title: str
    date: date
    start_time: time
    end_time: time
    duration_minutes: int
    reason: str
    status: EntryStatus = "pending"


class AtRiskTask(BaseModel):
    task_id: int
    title: str
    deadline: datetime
    remaining_hours: float
    scheduled_hours: float
    shortfall_hours: float
    reason: str


class StudySchedule(BaseModel):
    """Structured schedule produced by the deterministic scheduler."""

    id: Optional[int] = None
    status: ScheduleStatus = "proposed"
    created_at: Optional[datetime] = None
    start_date: date
    end_date: date
    entries: list[ScheduleEntry] = Field(default_factory=list)
    at_risk: list[AtRiskTask] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    excluded_dates: list[date] = Field(default_factory=list)
    validation_passed: bool = False
    validation_errors: list[str] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)
    thread_id: Optional[str] = None

    @property
    def total_hours(self) -> float:
        return round(sum(e.duration_minutes for e in self.entries) / 60, 2)


class EntryStatusUpdate(BaseModel):
    status: EntryStatus


# --------------------------------------------------------------------------
# Agent / API
# --------------------------------------------------------------------------
class RequestAnalysis(BaseModel):
    """Structured output of the 'understand' node."""

    intent: Literal[
        "query_tasks",
        "prioritise",
        "create_schedule",
        "reschedule",
        "add_task",
        "update_task",
        "complete_task",
        "progress",
        "explain",
        "general",
    ] = Field(description="The main thing the student wants.")
    summary: str = Field(description="One-sentence restatement of the request.")
    needs_schedule: bool = Field(
        description="True if a new or revised study schedule should be produced."
    )


class AgentRunRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    thread_id: str = Field("default", min_length=1, max_length=100)


class ScheduleGenerateRequest(BaseModel):
    thread_id: str = Field("planner", min_length=1, max_length=100)
    days: int = Field(7, ge=1, le=21)
    instructions: str = Field("", max_length=1000)
    exclude_public_holidays: bool = False


class ScheduleApproveRequest(BaseModel):
    approved: bool
    thread_id: Optional[str] = None
    schedule_id: Optional[int] = None
    feedback: str = Field("", max_length=1000)

    @model_validator(mode="after")
    def _needs_target(self) -> "ScheduleApproveRequest":
        if not self.thread_id and self.schedule_id is None:
            raise ValueError("Provide thread_id (agent approval) or schedule_id")
        return self


class TraceStep(BaseModel):
    node: str
    detail: str


class AgentResponse(BaseModel):
    thread_id: str
    reply: str
    status: Literal["completed", "awaiting_approval"]
    intent: Optional[str] = None
    proposed_schedule: Optional[StudySchedule] = None
    trace: list[TraceStep] = Field(default_factory=list)
    tool_calls: list[dict] = Field(default_factory=list)
    llm_used: bool = True


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_name: Optional[str] = None


class DashboardStats(BaseModel):
    total: int
    pending: int
    completed: int
    overdue: int
    completion_percent: float
    total_estimated_hours: float
    remaining_hours: float
    upcoming: list[Task]
    today_sessions: list[ScheduleEntry]


class PlanningEvent(BaseModel):
    id: int
    created_at: datetime
    thread_id: Optional[str]
    event_type: str
    task_id: Optional[int]
    details: str
