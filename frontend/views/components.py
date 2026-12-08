"""Reusable UI pieces built on theme.py: date and priority formatting, the
week calendar, session lists, schedule summaries, the agent trace and
plain-English error messages."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape

import streamlit as st

from frontend import api_client as api
from frontend.views.theme import dot, html, note

# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------
SESSION_LABEL = {"proposed": "Proposed", "pending": "Planned", "completed": "Done", "missed": "Missed"}


def due_label(deadline_iso: str, completed: bool = False) -> tuple[str, str]:
    """('in 2 days', css class) plus the date is shown separately by callers via due_date()."""
    dl = datetime.fromisoformat(deadline_iso)
    if completed:
        return "done", ""
    days = (dl.date() - date.today()).days
    if dl < datetime.now():
        late = max(1, -days) if days < 0 else 0
        return ("overdue" if late == 0 else f"{late} day{'s' if late > 1 else ''} overdue"), "text-red"
    if days == 0:
        return f"today, {dl:%H:%M}", "text-amber"
    if days == 1:
        return "tomorrow", "text-amber"
    return f"in {days} days", ""


def due_date(deadline_iso: str) -> str:
    dl = datetime.fromisoformat(deadline_iso)
    return f"{dl:%a} {dl.day} {dl:%b}"


def hours(h: float) -> str:
    h = round(h, 1)
    return f"{h:g} h"


def duration(minutes: int) -> str:
    """90 -> '1 h 30 min', 60 -> '1 h', 45 -> '45 min'."""
    h, m = divmod(int(minutes), 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} min" if m else "") if x) or "0 min"


def priority_dot(level: str | None) -> str:
    """A small coloured dot; the level name is in the tooltip and nearby text."""
    if not level:
        return ""
    return f"<span title='{escape(level)} priority'>{dot('p-' + level.lower())}</span>"


def friendly_date(d: date) -> str:
    if d == date.today():
        return "Today"
    if d == date.today() + timedelta(days=1):
        return "Tomorrow"
    return f"{d:%A} {d.day} {d:%B}"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
def explain_error(exc) -> tuple[str, str]:
    """Turn an ApiError into a (title, plain-English body) pair for students."""
    status = getattr(exc, "status", None)
    detail = getattr(exc, "detail", str(exc))
    if isinstance(detail, dict):
        detail = detail.get("message", str(detail))
    text = str(detail)
    if status == 0 and "reach" in text:
        return "Can't reach the backend", "The FastAPI server isn't running. Start the app with ./start.sh."
    if status == 0:
        return "The request didn't finish", text
    if status == 503 and "GOOGLE_API_KEY" in text:
        return "Gemini isn't configured", "Add GOOGLE_API_KEY to the .env file and restart with ./start.sh."
    if status == 503:
        return ("Gemini is unavailable right now",
                "Every configured Gemini model is busy, out of today's free quota or not available. Your message is "
                "saved in this conversation, so nothing is lost. Please try again in a minute.")
    if status == 409:
        return "Already working on it", "The agent is still busy with your previous request in this conversation."
    if status == 422:
        return "Please check the values", text
    if status == 404:
        return "Not found", text
    return "Something went wrong", text


def show_error(exc) -> None:
    title, body = explain_error(exc)
    note(title, body, "error")
    detail = getattr(exc, "detail", None)
    if getattr(exc, "status", None) == 503 and detail and "GOOGLE_API_KEY" not in str(detail):
        with st.expander("Technical details"):
            st.code(str(detail.get("message", detail) if isinstance(detail, dict) else detail), language="text")


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------
def session_status(entry: dict, schedule_status: str) -> str:
    """proposed | pending | completed | missed (a past, unticked session counts as missed)."""
    if schedule_status == "proposed":
        return "proposed"
    if entry["status"] == "pending":
        end = datetime.fromisoformat(f"{entry['date']}T{entry['end_time']}")
        if end < datetime.now():
            return "missed"
    return entry["status"]


def legend(proposed: bool = True) -> None:
    items = ([("Proposed", "background:transparent;box-shadow:inset 0 0 0 1px #D9D6EE")] if proposed else []) + [
        ("Planned", "background:var(--soft)"),
        ("Done", "background:transparent;box-shadow:inset 0 -2px 0 var(--green)"),
        ("Missed", "background:transparent;box-shadow:inset 0 -2px 0 var(--red)"),
    ]
    html("<div class='key'>" + "".join(f"<span><i style='{style}'></i>{name}</span>" for name, style in items)
         + "</div>")


def week_calendar(schedule: dict, start: date | None = None, max_days: int = 7) -> None:
    """Columns separated by hairlines; one quiet block per study session."""
    by_day = defaultdict(list)
    for e in schedule["entries"]:
        by_day[e["date"]].append(e)
    first = start or date.fromisoformat(schedule["start_date"])
    last = date.fromisoformat(schedule["end_date"])
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)][:max_days]
    if not days:
        return
    cells = []
    for d in days:
        sessions = sorted(by_day.get(d.isoformat(), []), key=lambda e: e["start_time"])
        total = sum(e["duration_minutes"] for e in sessions) / 60
        body = "".join(
            f"<div class='ss {session_status(e, schedule['status'])}' title='{escape(e['reason'])}'>"
            f"<div class='t'>{e['start_time'][:5]}–{e['end_time'][:5]}</div>"
            f"<div class='n'>{escape(e['task_title'])}</div></div>" for e in sessions
        ) or "<div class='wk-free'>Free</div>"
        foot = f"<div class='wk-total'>{hours(total)}</div>" if sessions else ""
        cells.append(f"<div class='wk-day{' today' if d == date.today() else ''}'><div class='wk-head'>"
                     f"<span class='wk-num'>{d.day}</span><span class='wk-dow'>{d:%a}</span></div>{body}{foot}</div>")
    html(f"<div class='wk' style='grid-template-columns: repeat({len(days)}, minmax(0, 1fr))'>{''.join(cells)}</div>")


def summary_line(schedule: dict) -> str:
    """'21 sessions · 21 h over 6 days · 4 tasks · 1 at risk' as plain text."""
    entries = schedule["entries"]
    total = sum(e["duration_minutes"] for e in entries) / 60
    days = len({e["date"] for e in entries})
    tasks = len({e["task_id"] for e in entries})
    risk = len(schedule.get("at_risk", []))
    risk_txt = (f"<span class='text-red'>{risk} task{'s' if risk != 1 else ''} at risk</span>" if risk
                else "every deadline fits")
    return (f"{len(entries)} sessions · {hours(total)} over {days} day{'s' if days != 1 else ''} · "
            f"{tasks} task{'s' if tasks != 1 else ''} · {risk_txt}")


def validation_and_risks(schedule: dict) -> None:
    """Validation result and at-risk tasks as quiet text rows."""
    if schedule.get("validation_passed"):
        html("<div class='meta' title='No overlaps, breaks respected, within your daily limit and study window, "
             "nothing after a deadline, all due work scheduled or flagged.'><span class='text-green'>✓</span>&nbsp; "
             "Passed every scheduling check</div>")
    elif schedule.get("validation_errors"):
        note("Failed validation", " · ".join(schedule["validation_errors"][:4]), "error")
    risks = schedule.get("at_risk", [])
    if risks:
        html("<div class='rows' style='margin-top:14px'>" + "".join(
            f"<div class='row'>{dot('s-bad')}<div class='row-main'><div class='row-title'>{escape(a['title'])}</div>"
            f"<div class='row-sub wrap'>{escape(a['reason'])}</div></div>"
            f"<div class='row-side text-red'>{hours(a['shortfall_hours'])} short</div></div>" for a in risks)
            + "</div>")


def changes_list(schedule: dict) -> None:
    changes = schedule.get("changes") or []
    if changes:
        html("".join(f"<div class='meta' style='padding:2px 0;color:var(--text-2)'>— {escape(c)}</div>"
                     for c in changes))


def session_rows(schedule: dict, actions: bool = False, key_prefix: str = "s", reasons: bool = True) -> None:
    """Sessions grouped by day, each with its status and the agent's reason.
    With actions=True, planned sessions get Done / Missed (and Undo) controls."""
    by_day = defaultdict(list)
    for e in sorted(schedule["entries"], key=lambda e: (e["date"], e["start_time"])):
        by_day[e["date"]].append(e)
    for day, entries in by_day.items():
        html(f"<div class='label' style='margin:26px 0 6px'>{friendly_date(date.fromisoformat(day))}</div>")
        if not actions:
            html("<div class='rows'>" + "".join(_session_html(e, schedule, "row", reasons) for e in entries) + "</div>")
            continue
        with st.container(key=f"lines-{key_prefix}-{day}"):
            for e in entries:
                _session_line(e, schedule, key_prefix, reasons)


def _session_html(e: dict, schedule: dict, cls: str, reasons: bool = True) -> str:
    status = session_status(e, schedule["status"])
    tone = {"completed": "text-green", "missed": "text-red"}.get(status, "meta")
    sub = f"<div class='row-sub' title='{escape(e['reason'])}'>{escape(e['reason'])}</div>" if reasons else ""
    return (f"<div class='{cls}' title='{escape(e['reason'])}'><div class='row-time'>{e['start_time'][:5]}–{e['end_time'][:5]}</div>"
            f"<div class='row-main'><div class='row-title' style='font-weight:400'>{escape(e['task_title'])}</div>{sub}</div>"
            f"<div class='row-side {tone}'>{SESSION_LABEL[status] if status in ('completed', 'missed') else ''}</div></div>")


def _session_line(e: dict, schedule: dict, key_prefix: str, reasons: bool = True) -> None:
    with st.container(key=f"line-{key_prefix}-{e['id']}"):
        c_row, c_a, c_b = st.columns([7, 0.6, 0.6], vertical_alignment="center", gap="small")
        with c_row:
            html(_session_html(e, schedule, "cell", reasons))
        if e["status"] in ("completed", "missed"):
            if c_a.button("", key=f"{key_prefix}-undo-{e['id']}", type="tertiary", icon=":material/undo:",
                          help="Set this session back to planned"):
                _set_entry(e["id"], "pending")
        else:
            if c_a.button("", key=f"{key_prefix}-done-{e['id']}", type="tertiary", icon=":material/check:",
                          help="Done (reduces the task's remaining hours)"):
                _set_entry(e["id"], "completed")
            if c_b.button("", key=f"{key_prefix}-miss-{e['id']}", type="tertiary", icon=":material/close:",
                          help="Missed (the work stays in the task's remaining hours)"):
                _set_entry(e["id"], "missed")


def _set_entry(entry_id: int, status: str) -> None:
    try:
        api.set_entry_status(entry_id, status)
        st.rerun()
    except api.ApiError as exc:
        show_error(exc)


# ---------------------------------------------------------------------------
# Agent trace
# ---------------------------------------------------------------------------
def agent_trace(response: dict) -> None:
    """The LangGraph nodes that ran and the tools Gemini called, folded away by default."""
    trace = response.get("trace") or []
    if not trace:
        return
    with st.expander(f"Show reasoning steps ({len(trace)})"):
        html("<div class='trace'>" + "".join(
            f"<div><span class='n'>{i}</span><span class='node'>{escape(s['node'])}</span>"
            f"<span>{escape(s['detail'])}</span></div>" for i, s in enumerate(trace, 1)) + "</div>")
        calls = response.get("tool_calls") or []
        if calls:
            html("<div class='trace' style='margin-top:10px'>" + "".join(
                f"<div><span class='n'>→</span><span class='node'>{escape(c['tool'])}</span>"
                f"<span>{escape(str(c['args']))} · {escape(c.get('status', '?'))}</span></div>" for c in calls)
                + "</div>")
