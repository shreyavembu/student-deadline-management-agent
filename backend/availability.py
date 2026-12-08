"""Study-time availability helpers, shared by priority scoring and scheduling."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from backend.models import Preferences


def is_study_day(d: date, prefs: Preferences, excluded: Iterable[date] = ()) -> bool:
    weekday = d.strftime("%A")
    return weekday in prefs.study_days and d not in prefs.unavailable_dates and d not in set(excluded)


def round_up(dt: datetime, minutes: int = 15) -> datetime:
    dt = dt.replace(second=0, microsecond=0)
    extra = (-dt.minute) % minutes
    return dt + timedelta(minutes=extra)


def study_window(d: date, prefs: Preferences, now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    """Start/end of the study window on day d (today's window starts no earlier than now)."""
    start = datetime.combine(d, prefs.study_start_time)
    end = datetime.combine(d, prefs.study_end_time)
    if now is not None and d == now.date():
        start = max(start, round_up(now))
    return start, end


def available_hours_between(prefs: Preferences, start: datetime, end: datetime,
                            excluded: Iterable[date] = ()) -> float:
    """Estimated study hours available between two moments.

    For every study day the usable time is the study window (clipped to
    [start, end]) reduced by the share of time taken by breaks, and capped by
    the daily study-hour limit.
    """
    if end <= start:
        return 0.0
    excluded = set(excluded)
    efficiency = prefs.session_minutes / (prefs.session_minutes + prefs.break_minutes)
    total = 0.0
    d = start.date()
    while d <= end.date():
        if is_study_day(d, prefs, excluded):
            w_start, w_end = study_window(d, prefs)
            w_start, w_end = max(w_start, start), min(w_end, end)
            if w_end > w_start:
                window_hours = (w_end - w_start).total_seconds() / 3600
                total += min(window_hours * efficiency, prefs.daily_study_hours)
        d += timedelta(days=1)
    return round(total, 2)
