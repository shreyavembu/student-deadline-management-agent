"""Scenarios 3-6: prioritisation, schedule generation, overlap detection, deadlines."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from backend import repository
from backend.models import ScheduleEntry, StudySchedule, TaskUpdate
from backend.priority import rank_tasks
from backend.scheduler import generate_schedule, validate_schedule
from tests.conftest import add


def test_3_prioritise_tasks_with_different_deadlines(db):
    far = add("Due in 10 days", 10, 3)
    near = add("Due tomorrow", 1, 3)
    mid = add("Due in 5 days", 5, 3)
    ranked = rank_tasks(repository.list_tasks("pending"), repository.get_preferences(), datetime.now())
    assert [p.task_id for p in ranked] == [near.id, mid.id, far.id]
    assert ranked[0].urgency > ranked[1].urgency > ranked[2].urgency
    assert "due in" in ranked[0].explanation


def test_3b_overdue_and_completed_tasks(db):
    overdue = add("Overdue", -1, 2)
    done = add("Done", 2, 2)
    repository.update_task(done.id, TaskUpdate(status="completed"))
    ranked = {p.task_id: p for p in rank_tasks(repository.list_tasks(), repository.get_preferences(), datetime.now())}
    assert ranked[overdue.id].is_overdue and ranked[overdue.id].urgency == 1.0
    assert ranked[done.id].score == 0


def test_3c_importance_breaks_equal_deadlines(db):
    low = add("Low importance", 4, 3, importance="Low")
    high = add("High importance", 4, 3, importance="High")
    ranked = rank_tasks(repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert ranked[0].task_id == high.id and ranked[1].task_id == low.id


def test_4_generate_valid_schedule(demo_tasks):
    tasks, prefs, now = repository.list_tasks(), repository.get_preferences(), datetime.now()
    schedule = generate_schedule(tasks, prefs, now, days=7)
    assert schedule.entries, "expected study sessions"
    assert validate_schedule(schedule, tasks, prefs, now) == []

    per_day = defaultdict(int)
    per_task = defaultdict(int)
    for e in schedule.entries:
        per_day[e.date] += e.duration_minutes
        per_task[e.task_id] += e.duration_minutes
        assert e.reason  # every session explains why it was chosen
        assert e.duration_minutes <= prefs.session_minutes
    assert max(per_day.values()) <= prefs.daily_study_hours * 60
    for t in tasks:  # never more than the task requires
        assert per_task[t.id] <= t.remaining_hours * 60
    # Every task is either fully scheduled or flagged as at risk.
    at_risk = {a.task_id for a in schedule.at_risk}
    for t in tasks:
        assert per_task[t.id] == t.remaining_hours * 60 or t.id in at_risk


def test_4b_schedule_respects_study_days_and_unavailable_dates(db):
    prefs = repository.get_preferences()
    tomorrow = datetime.now().date() + timedelta(days=1)
    prefs.unavailable_dates = [tomorrow]
    prefs.study_days = [d for d in prefs.study_days if d != (tomorrow + timedelta(days=1)).strftime("%A")]
    repository.save_preferences(prefs)
    add("Long task", 10, 20)
    schedule = generate_schedule(repository.list_tasks(), repository.get_preferences(), datetime.now(), days=7)
    dates = {e.date for e in schedule.entries}
    assert tomorrow not in dates
    assert tomorrow + timedelta(days=1) not in dates


def _entry(task, d, start, end):
    s, e = time.fromisoformat(start), time.fromisoformat(end)
    minutes = (datetime.combine(d, e) - datetime.combine(d, s)).seconds // 60
    return ScheduleEntry(task_id=task.id, task_title=task.title, date=d, start_time=s, end_time=e,
                         duration_minutes=minutes, reason="test")


def test_5_detect_schedule_overlaps(db):
    task = add("Overlap test", 5, 10)
    d = datetime.now().date() + timedelta(days=1)
    bad = StudySchedule(start_date=d, end_date=d + timedelta(days=6), entries=[
        _entry(task, d, "10:00", "11:00"), _entry(task, d, "10:30", "11:30")])
    errors = validate_schedule(bad, repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert any("Overlap" in e for e in errors)


def test_5b_detect_daily_capacity_and_missing_breaks(db):
    task = add("Capacity test", 5, 10)
    d = datetime.now().date() + timedelta(days=1)
    entries = [_entry(task, d, f"{h:02d}:00", f"{h + 1:02d}:00") for h in range(8, 13)]  # 5h, no breaks
    bad = StudySchedule(start_date=d, end_date=d + timedelta(days=6), entries=entries)
    errors = validate_schedule(bad, repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert any("Daily limit exceeded" in e for e in errors)
    assert any("Break too short" in e for e in errors)


def test_5c_detect_invalid_task_reference_and_unaccounted_work(db):
    task = add("Real task", 2, 3)
    d = datetime.now().date() + timedelta(days=1)
    ghost = _entry(task, d, "09:00", "10:00").model_copy(update={"task_id": 999})
    bad = StudySchedule(start_date=d, end_date=d + timedelta(days=6), entries=[ghost])
    errors = validate_schedule(bad, repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert any("does not exist" in e for e in errors)
    assert any("not scheduled and not flagged" in e for e in errors)


def test_6_never_schedule_beyond_deadline(db):
    # 5 hours of work due in 3 hours: impossible -> partial plan + flagged at risk.
    urgent = add("Due in three hours", 0.125, 5, importance="High")
    add("Other work", 6, 4)
    tasks, prefs, now = repository.list_tasks(), repository.get_preferences(), datetime.now()
    schedule = generate_schedule(tasks, prefs, now, days=7)
    for e in schedule.entries:
        task = next(t for t in tasks if t.id == e.task_id)
        assert datetime.combine(e.date, e.end_time) <= task.deadline
    risk = {a.task_id: a for a in schedule.at_risk}
    assert urgent.id in risk and risk[urgent.id].shortfall_hours > 0
    assert validate_schedule(schedule, tasks, prefs, now) == []


def test_6b_validator_catches_session_after_deadline(db):
    task = add("Deadline tomorrow", 1, 3)
    d = task.deadline.date() + timedelta(days=1)
    late = StudySchedule(start_date=d, end_date=d, entries=[_entry(task, d, "09:00", "10:00")])
    errors = validate_schedule(late, repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert any("after the task deadline" in e for e in errors)


def test_6c_overdue_task_is_flagged_not_scheduled(db):
    overdue = add("Overdue", -1, 2)
    schedule = generate_schedule(repository.list_tasks(), repository.get_preferences(), datetime.now())
    assert all(e.task_id != overdue.id for e in schedule.entries)
    assert any(a.task_id == overdue.id and "passed" in a.reason for a in schedule.at_risk)


def test_session_completion_reduces_remaining_effort(db):
    task = add("Session test", 5, 3)
    s = repository.save_schedule(generate_schedule(repository.list_tasks(), repository.get_preferences(),
                                                   datetime.now(), days=5))
    first = s.entries[0]
    repository.update_entry_status(first.id, "completed")
    assert repository.get_task(task.id).remaining_hours == 3 - first.duration_minutes / 60
    repository.update_entry_status(first.id, "pending")  # undo
    assert repository.get_task(task.id).remaining_hours == 3
