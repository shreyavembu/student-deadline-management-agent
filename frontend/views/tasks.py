"""My Tasks: a compact list - add, edit, complete, reopen and delete tasks (all via the FastAPI backend)."""
from datetime import date, datetime, time, timedelta
from html import escape

import streamlit as st

from frontend import api_client as api
from frontend.views.components import due_date, due_label, hours, show_error
from frontend.views.theme import empty, html, page_header

TYPES = ["Assignment", "Examination", "Presentation", "Other"]
LEVELS = ["Low", "Medium", "High"]
DIFFS = ["Easy", "Medium", "Hard"]

ROW_CSS = """<style>
.task-title { font-size: 15px; font-weight: 500; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-title.done { color: var(--muted); font-weight: 400; text-decoration: line-through; text-decoration-color: var(--faint); }
</style>"""


def _task_fields(prefix: str, t: dict) -> dict | None:
    """Form fields shared by the add and edit dialogs. Returns the payload when submitted."""
    dl = datetime.fromisoformat(t["deadline"]) if t else datetime.combine(date.today() + timedelta(days=3), time(23, 59))
    with st.form(f"{prefix}-form", border=False):
        title = st.text_input("Title", value=t.get("title", ""), placeholder="e.g. Machine Learning Assignment 4")
        description = st.text_area("Notes", value=t.get("description", ""), height=76,
                                   placeholder="Optional")
        c1, c2, c3 = st.columns(3)
        task_type = c1.selectbox("Type", TYPES, index=TYPES.index(t.get("task_type", "Assignment")))
        importance = c2.selectbox("Importance", LEVELS, index=LEVELS.index(t.get("importance", "Medium")))
        difficulty = c3.selectbox("Difficulty", DIFFS, index=DIFFS.index(t.get("difficulty", "Medium")))
        c4, c5 = st.columns(2)
        d = c4.date_input("Deadline", value=dl.date(), format="DD/MM/YYYY")
        tm = c5.time_input("Time", value=dl.time(), step=900)
        c6, c7 = st.columns(2)
        est = c6.number_input("Estimated effort (hours)", min_value=0.25, max_value=200.0, step=0.5,
                              value=float(t.get("estimated_hours", 3.0)))
        rem = None
        if t:  # new tasks start with remaining = estimate
            rem = c7.number_input("Hours still left", min_value=0.0, max_value=200.0, step=0.5,
                                  value=float(t["remaining_hours"]))
        else:
            c7.caption("Hours left start at the estimate and go down as you complete study sessions.")
        submitted = st.form_submit_button("Save" if t else "Add task", type="primary")
    if not submitted:
        return None
    if not title.strip():
        st.error("Please give the task a title.")
        return None
    payload = {"title": title.strip(), "description": description, "task_type": task_type,
               "importance": importance, "difficulty": difficulty,
               "deadline": datetime.combine(d, tm).isoformat(), "estimated_hours": est}
    if rem is not None:
        payload["remaining_hours"] = rem
    return payload


@st.dialog("New task", width="large")
def _add_dialog():
    payload = _task_fields("add", {})
    if payload:
        try:
            created = api.create_task(payload)
            st.session_state["task_flash"] = f"Added “{created['title']}”."
            st.rerun()
        except api.ApiError as exc:
            show_error(exc)


@st.dialog("Edit task", width="large")
def _edit_dialog(task: dict):
    payload = _task_fields(f"edit-{task['id']}", task)
    if payload:
        try:
            api.update_task(task["id"], payload)
            st.session_state["task_flash"] = f"Saved “{payload['title']}”."
            st.rerun()
        except api.ApiError as exc:
            show_error(exc)


@st.dialog("Delete task")
def _delete_dialog(task: dict):
    st.write(f"Delete **{task['title']}**? Its scheduled study sessions are removed too. This can't be undone.")
    c1, c2, _ = st.columns([1, 1, 2])
    if c1.button("Delete", type="primary"):
        try:
            api.delete_task(task["id"])
            st.session_state["task_flash"] = f"Deleted “{task['title']}”."
            st.rerun()
        except api.ApiError as exc:
            show_error(exc)
    if c2.button("Cancel", type="tertiary"):
        st.rerun()


def _act(fn, flash: str):
    try:
        fn()
        st.session_state["task_flash"] = flash
        st.rerun()
    except api.ApiError as exc:
        show_error(exc)


def render():
    try:
        tasks = api.list_tasks()
        prios = {p["task_id"]: p for p in api.priorities()}
    except api.ApiError as exc:
        page_header("My Tasks")
        show_error(exc)
        return

    pending = [t for t in tasks if t["status"] == "pending"]
    overdue = sum(t["is_overdue"] for t in pending)
    lead = (f"{len(pending)} open · {hours(sum(t['remaining_hours'] for t in pending))} of work"
            + (f" · <span class='text-red'>{overdue} overdue</span>" if overdue else ""))
    head, btn = st.columns([5, 1], vertical_alignment="bottom")
    with head:
        page_header("My Tasks", lead)
    with btn:
        if st.button("New task", icon=":material/add:", type="tertiary", use_container_width=True):
            _add_dialog()
    if flash := st.session_state.pop("task_flash", None):
        st.toast(flash)

    st.write("")
    c1, c2, c3 = st.columns([2.2, 2.4, 1.4], vertical_alignment="center")
    view = c1.segmented_control("Show", ["Open", "Completed", "All"], default="Open", key="task_view",
                                label_visibility="collapsed") or "Open"
    query = c2.text_input("Search", placeholder="Search", key="task_q", label_visibility="collapsed",
                          icon=":material/search:")
    sort = c3.selectbox("Sort", ["By deadline", "By priority"], key="task_sort", label_visibility="collapsed")

    status_for = {"Open": "pending", "Completed": "completed"}
    shown = tasks if view == "All" else [t for t in tasks if t["status"] == status_for[view]]
    if query.strip():
        q = query.strip().lower()
        shown = [t for t in shown if q in t["title"].lower() or q in t["description"].lower()]
    if sort == "By priority":
        shown.sort(key=lambda t: -(prios.get(t["id"], {}).get("score") or -1))

    html(ROW_CSS)
    if not shown:
        empty("No tasks match." if query else "Nothing here yet. Use “New task” to add one.")
        return

    with st.container(key="lines-tasks"):
        for t in shown:
            done = t["status"] == "completed"
            p = prios.get(t["id"])
            when, cls = due_label(t["deadline"], completed=done)
            # One quiet sub-line. Importance, difficulty and the priority score are in the
            # edit dialog and on the planner's Priorities tab, so they are not repeated here.
            sub = f"{t['task_type']} · " + ("completed" if done else f"{hours(t['remaining_hours'])} left")
            tip = escape(t["description"] or (p["explanation"] if p and not done else ""))
            with st.container(key=f"line-task-{t['id']}"):
                c_chk, c_main, c_due, c_e, c_d = st.columns([0.45, 6, 2.6, 0.4, 0.4], vertical_alignment="center")
                if done:
                    if c_chk.button("", key=f"reopen-{t['id']}", icon=":material/check_circle:", type="tertiary",
                                    help="Completed. Click to reopen"):
                        _act(lambda: api.update_task(t["id"], {"status": "pending"}), f"Reopened “{t['title']}”.")
                elif c_chk.button("", key=f"done-{t['id']}", icon=":material/radio_button_unchecked:",
                                  type="tertiary", help="Mark completed"):
                    _act(lambda: api.complete_task(t["id"]), f"Completed “{t['title']}”.")
                with c_main:
                    html(f"<div class='task-title{' done' if done else ''}' title='{tip}'>{escape(t['title'])}</div>"
                         f"<div class='row-sub' style='margin-top:2px'>{escape(sub)}</div>")
                with c_due:
                    dl = datetime.fromisoformat(t["deadline"])
                    html(f"<div class='row-side'><span class='meta' title='{dl:%H:%M}'>{due_date(t['deadline'])}</span>"
                         + ("" if done else f"<span class='{cls or 'meta'}' style='margin-left:14px'>{escape(when)}</span>")
                         + "</div>")
                if c_e.button("", key=f"edit-{t['id']}", icon=":material/edit:", help="Edit", type="tertiary"):
                    _edit_dialog(t)
                if c_d.button("", key=f"del-{t['id']}", icon=":material/delete:", help="Delete", type="tertiary"):
                    _delete_dialog(t)
