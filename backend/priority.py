"""Transparent, deterministic task prioritisation.

Score (0-100) = 100 x weighted sum of four factors, each between 0 and 1:

  factor              weight   how it is computed
  ------------------  ------   ---------------------------------------------------
  urgency              0.40    1.0 if overdue, else 1 - days_left / 14 (min 0)
  workload_pressure    0.25    remaining_hours / study hours available before deadline
                               (1.0 if overdue or no time is left)
  importance           0.20    Low 0.3 / Medium 0.6 / High 1.0
  difficulty           0.15    Easy 0.3 / Medium 0.6 / Hard 1.0

Completed tasks (or tasks with no remaining effort) get score 0.
Levels: Critical >= 75, High >= 55, Medium >= 35, otherwise Low.

The LLM never computes these numbers; it receives them from the
calculate_task_priority tool and explains them in plain language.
"""
from __future__ import annotations

from datetime import datetime

from backend.availability import available_hours_between
from backend.models import Preferences, PriorityBreakdown, Task

WEIGHTS = {"urgency": 0.40, "workload_pressure": 0.25, "importance": 0.20, "difficulty": 0.15}
IMPORTANCE_VALUE = {"Low": 0.3, "Medium": 0.6, "High": 1.0}
DIFFICULTY_VALUE = {"Easy": 0.3, "Medium": 0.6, "Hard": 1.0}
URGENCY_HORIZON_DAYS = 14


def _level(score: float) -> str:
    if score >= 75:
        return "Critical"
    if score >= 55:
        return "High"
    if score >= 35:
        return "Medium"
    return "Low"


def score_task(task: Task, prefs: Preferences, now: datetime) -> PriorityBreakdown:
    days_left = (task.deadline - now).total_seconds() / 86400
    overdue = task.status == "pending" and days_left < 0
    remaining = task.remaining_hours if task.status == "pending" else 0.0
    available = 0.0 if overdue else available_hours_between(prefs, now, task.deadline)

    if remaining <= 0:
        return PriorityBreakdown(
            task_id=task.id, title=task.title, score=0.0, level="Low", urgency=0.0,
            workload_pressure=0.0, importance=IMPORTANCE_VALUE[task.importance],
            difficulty=DIFFICULTY_VALUE[task.difficulty], is_overdue=False,
            days_until_deadline=round(days_left, 2), remaining_hours=0.0,
            available_hours_before_deadline=available,
            explanation="Completed or no remaining effort, so it needs no study time.",
        )

    urgency = 1.0 if overdue else max(0.0, 1 - days_left / URGENCY_HORIZON_DAYS)
    pressure = 1.0 if available <= 0 else min(1.0, remaining / available)
    importance = IMPORTANCE_VALUE[task.importance]
    difficulty = DIFFICULTY_VALUE[task.difficulty]
    score = 100 * (WEIGHTS["urgency"] * urgency + WEIGHTS["workload_pressure"] * pressure
                   + WEIGHTS["importance"] * importance + WEIGHTS["difficulty"] * difficulty)

    if overdue:
        timing = f"OVERDUE by {abs(days_left):.1f} days"
    else:
        timing = f"due in {days_left:.1f} days"
    explanation = (
        f"{timing} (urgency {urgency:.2f}); needs {remaining:g}h of the ~{available:g}h of study time "
        f"available before the deadline (workload pressure {pressure:.2f}); "
        f"{task.importance} importance; {task.difficulty} difficulty."
    )
    return PriorityBreakdown(
        task_id=task.id, title=task.title, score=round(score, 1), level=_level(score),
        urgency=round(urgency, 3), workload_pressure=round(pressure, 3),
        importance=importance, difficulty=difficulty, is_overdue=overdue,
        days_until_deadline=round(days_left, 2), remaining_hours=remaining,
        available_hours_before_deadline=available, explanation=explanation,
    )


def rank_tasks(tasks: list[Task], prefs: Preferences, now: datetime) -> list[PriorityBreakdown]:
    """Score every task and sort from highest to lowest priority.
    Ties are broken by the earlier deadline."""
    scored = [(score_task(t, prefs, now), t.deadline) for t in tasks]
    scored.sort(key=lambda pair: (-pair[0].score, pair[1]))
    return [p for p, _ in scored]
