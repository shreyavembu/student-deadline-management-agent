"""Deterministic scheduling and schedule validation.

Design decision: the numbers in a study plan (dates, times, hours) are
computed by ordinary Python code, never by the LLM. The LLM decides *when*
to build a schedule and *explains* it, but cannot invent times or deadlines.

The same module also contains the independent validator used by the
LangGraph 'review' node. The validator does not trust the scheduler: it
re-checks every constraint from scratch.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Iterable, Optional

from backend.availability import available_hours_between, is_study_day, study_window
from backend.models import AtRiskTask, Preferences, ScheduleEntry, StudySchedule, Task
from backend.priority import rank_tasks

MIN_SESSION_MINUTES = 15
# A deadline is "tight" when the work due by it leaves less than this many
# sessions of spare time. Tight tasks are scheduled in deadline order.
TIGHT_SLACK_SESSIONS = 2


# --------------------------------------------------------------------------
# Schedule generation
# --------------------------------------------------------------------------
def generate_schedule(
    tasks: list[Task],
    prefs: Preferences,
    now: datetime,
    days: int = 7,
    excluded_dates: Iterable[date] = (),
    task_ids: Optional[list[int]] = None,
) -> StudySchedule:
    """Build a day-by-day study schedule.

    Algorithm (greedy, slot by slot):
      1. Walk through each study day inside the planning horizon and create
         sessions of `session_minutes`, separated by `break_minutes`, inside the
         preferred window, until the daily hour limit is reached.
      2. For each session choose a task:
         - If some deadline is *tight* (the work due by it barely fits the
           remaining study time), work on the earliest such deadline (EDF).
         - Otherwise work on the task with the highest priority score.
      3. A task is only eligible if the session can finish before its deadline
         and it still has unallocated effort (never over-allocate).
      4. Work that could not be placed before its deadline is reported as
         'at risk' instead of being silently dropped.
    """
    excluded = set(excluded_dates)
    start_date = now.date()
    end_date = start_date + timedelta(days=days - 1)

    pending = [t for t in tasks if t.status == "pending" and t.remaining_hours > 0]
    if task_ids:
        pending = [t for t in pending if t.id in set(task_ids)]

    priorities = {p.task_id: p for p in rank_tasks(pending, prefs, now)}
    left = {t.id: int(round(t.remaining_hours * 60)) for t in pending}  # minutes still to place
    by_id = {t.id: t for t in pending}

    entries: list[ScheduleEntry] = []
    notes: list[str] = []
    day_cap = int(prefs.daily_study_hours * 60)

    d = start_date
    while d <= end_date:
        if d.strftime("%A") not in prefs.study_days:
            d += timedelta(days=1)
            continue
        if d in prefs.unavailable_dates:
            notes.append(f"{d.isoformat()} skipped: marked unavailable in preferences.")
            d += timedelta(days=1)
            continue
        if d in excluded:
            notes.append(f"{d.isoformat()} skipped: public holiday excluded on request.")
            d += timedelta(days=1)
            continue

        cursor, window_end = study_window(d, prefs, now)
        used = 0
        while True:
            room = min(prefs.session_minutes, day_cap - used,
                       int((window_end - cursor).total_seconds() // 60))
            if room < MIN_SESSION_MINUTES:
                break
            choice = _choose_task(by_id, left, priorities, prefs, cursor, excluded, room)
            if choice is None:
                break
            task, reason = choice
            minutes_to_deadline = int((task.deadline - cursor).total_seconds() // 60)
            length = min(room, left[task.id], minutes_to_deadline)
            end = cursor + timedelta(minutes=length)
            entries.append(ScheduleEntry(
                task_id=task.id, task_title=task.title, date=d,
                start_time=cursor.time(), end_time=end.time(),
                duration_minutes=length, reason=reason,
            ))
            left[task.id] -= length
            used += length
            cursor = end + timedelta(minutes=prefs.break_minutes)
        d += timedelta(days=1)

    at_risk = []
    horizon_end = datetime.combine(end_date, time(23, 59, 59))
    for t in pending:
        if left[t.id] <= 0:
            continue
        scheduled = round((int(round(t.remaining_hours * 60)) - left[t.id]) / 60, 2)
        short = round(left[t.id] / 60, 2)
        if t.deadline <= now:
            reason = (f"Deadline already passed ({t.deadline:%a %d %b %H:%M}). Nothing can be scheduled "
                      "before it; ask for an extension and update the deadline.")
        elif t.deadline <= horizon_end:
            avail = available_hours_between(prefs, now, t.deadline, excluded)
            reason = (f"Not enough study time before the deadline: {t.remaining_hours}h needed, "
                      f"{scheduled}h could be scheduled (about {avail}h of study time exists before "
                      f"{t.deadline:%a %d %b %H:%M}, shared with other tasks).")
        else:
            notes.append(f"'{t.title}': {short}h left to plan after {end_date.isoformat()} "
                         f"(deadline {t.deadline:%a %d %b}).")
            continue
        at_risk.append(AtRiskTask(
            task_id=t.id, title=t.title, deadline=t.deadline, remaining_hours=t.remaining_hours,
            scheduled_hours=scheduled, shortfall_hours=short, reason=reason,
        ))

    if not pending:
        notes.append("No pending tasks with remaining effort - nothing to schedule.")

    return StudySchedule(
        start_date=start_date, end_date=end_date, entries=entries, at_risk=at_risk,
        notes=notes, excluded_dates=sorted(excluded),
    )


def _choose_task(by_id, left, priorities, prefs, cursor, excluded, room):
    """Pick the task for the session starting at `cursor`. Returns (task, reason) or None."""
    eligible = []
    for tid, task in by_id.items():
        if left[tid] <= 0:
            continue
        needed = min(MIN_SESSION_MINUTES, left[tid])
        if task.deadline < cursor + timedelta(minutes=needed):
            continue  # cannot finish even a short session before the deadline
        eligible.append(task)
    if not eligible:
        return None

    # Deadline pressure check (classic EDF feasibility test): for each deadline,
    # compare the work due by then with the study time available until then.
    eligible.sort(key=lambda t: t.deadline)
    cumulative = 0
    tight = []
    for task in eligible:
        cumulative += left[task.id]
        capacity = available_hours_between(prefs, cursor, task.deadline, excluded) * 60
        slack = capacity - cumulative
        if slack < TIGHT_SLACK_SESSIONS * prefs.session_minutes:
            tight.append((task, cumulative, capacity))
    if tight:
        task, demand, capacity = tight[0]  # earliest tight deadline
        reason = (f"Deadline-critical: due {task.deadline:%a %d %b %H:%M}. Work due by then "
                  f"({demand / 60:.1f}h) nearly fills the study time left ({capacity / 60:.1f}h), "
                  "so it is scheduled in deadline order.")
        return task, reason

    best = max(eligible, key=lambda t: (priorities[t.id].score, -t.deadline.timestamp()))
    p = priorities[best.id]
    return best, f"Highest priority right now ({p.level}, score {p.score:.0f}/100): {p.explanation}"


# --------------------------------------------------------------------------
# Comparing schedules (used to explain what changed)
# --------------------------------------------------------------------------
def describe_changes(previous: Optional[StudySchedule], new: StudySchedule) -> list[str]:
    if previous is None:
        return ["First schedule for this period (no earlier schedule to compare with)."]

    def per_task(s: StudySchedule):
        hours, first = defaultdict(float), {}
        for e in s.entries:
            hours[e.task_title] += e.duration_minutes / 60
            first.setdefault(e.task_title, e.date)
        return hours, first

    old_h, old_first = per_task(previous)
    new_h, new_first = per_task(new)
    changes = []
    for title in sorted(set(old_h) | set(new_h)):
        o, n = round(old_h.get(title, 0), 2), round(new_h.get(title, 0), 2)
        if title not in old_h:
            changes.append(f"'{title}' added: {n}h scheduled.")
        elif title not in new_h:
            changes.append(f"'{title}' removed from the plan (previously {o}h).")
        elif abs(o - n) > 0.01:
            changes.append(f"'{title}': {o}h -> {n}h of study time.")
        if title in old_first and title in new_first and old_first[title] != new_first[title]:
            changes.append(f"'{title}' now starts on {new_first[title]:%a %d %b} "
                           f"(was {old_first[title]:%a %d %b}).")
    old_risk = {a.title for a in previous.at_risk}
    for a in new.at_risk:
        if a.title not in old_risk:
            changes.append(f"'{a.title}' is now at risk of missing its deadline.")
    for title in old_risk - {a.title for a in new.at_risk}:
        changes.append(f"'{title}' is no longer at risk.")
    return changes or ["No change in time allocation compared with the previous schedule."]


# --------------------------------------------------------------------------
# Validation (used by the LangGraph review node)
# --------------------------------------------------------------------------
def validate_schedule(schedule: StudySchedule, tasks: list[Task], prefs: Preferences,
                      now: datetime) -> list[str]:
    """Return a list of human-readable problems. Empty list = valid."""
    errors: list[str] = []
    by_id = {t.id: t for t in tasks}
    excluded = set(schedule.excluded_dates)
    allocated = defaultdict(int)
    per_day = defaultdict(list)

    for e in schedule.entries:
        label = f"{e.date} {e.start_time:%H:%M}-{e.end_time:%H:%M} '{e.task_title}'"
        start = datetime.combine(e.date, e.start_time)
        end = datetime.combine(e.date, e.end_time)
        task = by_id.get(e.task_id)

        # Task references
        if task is None:
            errors.append(f"{label}: task id {e.task_id} does not exist.")
            continue
        if task.status != "pending":
            errors.append(f"{label}: task {e.task_id} is already completed.")

        # Basic consistency
        if end <= start or int((end - start).total_seconds() // 60) != e.duration_minutes:
            errors.append(f"{label}: duration does not match start/end times.")
        if start < now.replace(second=0, microsecond=0) - timedelta(minutes=1) and e.status == "pending":
            errors.append(f"{label}: session starts in the past.")

        # Deadline
        if end > task.deadline:
            errors.append(f"{label}: ends after the task deadline ({task.deadline:%a %d %b %H:%M}).")

        # Availability preferences
        if not is_study_day(e.date, prefs, excluded):
            errors.append(f"{label}: {e.date:%A %d %b} is not an available study day.")
        if e.start_time < prefs.study_start_time or e.end_time > prefs.study_end_time:
            errors.append(f"{label}: outside the preferred study window "
                          f"{prefs.study_start_time:%H:%M}-{prefs.study_end_time:%H:%M}.")
        if e.duration_minutes > prefs.session_minutes:
            errors.append(f"{label}: longer than the preferred session length ({prefs.session_minutes} min).")

        allocated[e.task_id] += e.duration_minutes
        per_day[e.date].append((start, end, label))

    # Overlaps, breaks and daily capacity
    for d, sessions in per_day.items():
        sessions.sort()
        for (s1, e1, l1), (s2, e2, l2) in zip(sessions, sessions[1:]):
            if s2 < e1:
                errors.append(f"Overlap on {d}: {l1} and {l2}.")
            elif (s2 - e1) < timedelta(minutes=prefs.break_minutes):
                errors.append(f"Break too short on {d} between {l1} and {l2} "
                              f"(needs {prefs.break_minutes} min).")
        total_h = sum((e - s).total_seconds() for s, e, _ in sessions) / 3600
        if total_h > prefs.daily_study_hours + 1e-6:
            errors.append(f"Daily limit exceeded on {d}: {total_h:.2f}h scheduled, "
                          f"limit is {prefs.daily_study_hours}h.")

    # Never allocate more than a task needs
    for tid, minutes in allocated.items():
        task = by_id.get(tid)
        if task and minutes > task.remaining_hours * 60 + 1:
            errors.append(f"Task '{task.title}' is allocated {minutes / 60:.2f}h but only "
                          f"{task.remaining_hours}h of work remains.")

    # Incomplete work must be either scheduled or explicitly flagged as at risk
    at_risk_ids = {a.task_id for a in schedule.at_risk}
    horizon_end = datetime.combine(schedule.end_date, time(23, 59, 59))
    for t in tasks:
        if t.status != "pending" or t.remaining_hours <= 0 or t.deadline > horizon_end:
            continue
        if allocated[t.id] + 1 < t.remaining_hours * 60 and t.id not in at_risk_ids:
            errors.append(f"Task '{t.title}' (id {t.id}) is due within the plan with "
                          f"{t.remaining_hours - allocated[t.id] / 60:.2f}h of work not scheduled "
                          "and not flagged as at risk. Include it in the schedule.")
    return errors
