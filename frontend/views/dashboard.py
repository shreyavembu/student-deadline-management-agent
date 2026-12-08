"""Today: one overview sentence, today's study agenda, upcoming deadlines, one line of progress."""
from datetime import date, datetime
from html import escape

import streamlit as st

from frontend import api_client as api
from frontend.views import nav
from frontend.views.components import due_date, due_label, duration, hours, session_status, show_error
from frontend.views.theme import empty, html, label, page_header


def _greeting() -> str:
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def _overview(d: dict, pending: list) -> str:
    """'4 tasks remaining · 21 h of work · Next deadline tomorrow' (+ overdue, in red)."""
    n = d["pending"]
    parts = [f"{n} task{'s' if n != 1 else ''} remaining", f"{hours(d['remaining_hours'])} of work"]
    ahead = sorted((t for t in pending if not t["is_overdue"]), key=lambda t: t["deadline"])
    if ahead:
        when = due_label(ahead[0]["deadline"])[0]
        parts.append(f"Next deadline {when}")
    overdue = sum(t["is_overdue"] for t in pending)
    if overdue:
        parts.append(f"<span class='text-red'>{overdue} overdue</span>")
    return " · ".join(parts)


def render():
    try:
        d = api.dashboard()
        current = api.current_schedule()
        tasks = api.list_tasks()
    except api.ApiError as exc:
        page_header("Today")
        show_error(exc)
        return

    pending = [t for t in tasks if t["status"] == "pending"]
    page_header(_greeting(), _overview(d, pending), eyebrow=f"{date.today():%A} {date.today().day} {date.today():%B}")

    if current.get("proposed"):
        st.write("")
        nav.link("planner", f"A new study plan (#{current['proposed']['id']}) is waiting for your approval",
                 icon=":material/arrow_forward:")

    # ---- Today's agenda: the main focus ------------------------------------------------
    label("Study sessions")
    if not current.get("approved"):
        empty("No study plan yet.")
        nav.link("planner", "Create one in the planner")
    elif not d["today_sessions"]:
        empty("Nothing scheduled for today.")
    else:
        with st.container(key="lines-today"):
            for e in sorted(d["today_sessions"], key=lambda e: e["start_time"]):
                status = session_status(e, "approved")
                side = {"completed": "done", "missed": "missed"}.get(status, duration(e["duration_minutes"]))
                with st.container(key=f"line-today-{e['id']}"):
                    c_row, c_btn = st.columns([12, 0.7], vertical_alignment="center", gap="small")
                    c_row.markdown(
                        f"<div class='ag {status}'><div class='tm'>{e['start_time'][:5]}–{e['end_time'][:5]}</div>"
                        f"<div class='tk'>{escape(e['task_title'])}</div><div class='du'>{side}</div></div>",
                        unsafe_allow_html=True)
                    if e["status"] != "completed" and c_btn.button("", key=f"dash-done-{e['id']}", type="tertiary",
                                                                  icon=":material/check:", help="Mark as done"):
                        try:
                            api.set_entry_status(e["id"], "completed")
                            st.rerun()
                        except api.ApiError as exc:
                            show_error(exc)

    # ---- Upcoming deadlines -------------------------------------------------------------
    label("Deadlines")
    rows = sorted(pending, key=lambda t: t["deadline"])[:5]
    if not rows:
        empty("No deadlines ahead.")
    else:
        html("<div class='rows'>" + "".join(_deadline_row(t) for t in rows) + "</div>")
        if len(pending) > 5:
            nav.link("tasks", f"All {len(pending)} open tasks", icon=None)

    # ---- Progress, as one quiet line -----------------------------------------------------
    est = d["total_estimated_hours"]
    done_h = max(0.0, est - d["remaining_hours"])
    html(f"<div class='small' style='margin-top:56px'>{hours(done_h)} of {hours(est)} done · "
         f"{d['completed']} of {d['total']} tasks complete</div>")


def _deadline_row(t: dict) -> str:
    when, cls = due_label(t["deadline"])
    return (f"<div class='row' style='padding:11px 0'><div class='row-main'><div class='row-title' "
            f"style='font-weight:400'>{escape(t['title'])}</div></div>"
            f"<div class='row-side'><span class='meta' style='margin-right:18px'>{due_date(t['deadline'])}</span>"
            f"<span class='{cls or 'meta'}' style='display:inline-block;min-width:96px;text-align:right'>{when}</span></div></div>")
