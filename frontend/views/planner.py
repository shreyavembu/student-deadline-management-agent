"""AI Study Planner: generate → review → approve/reject, the active plan, and priorities.

Long agent requests run as background jobs (agent_jobs.py), so the page stays
responsive and a re-render cannot lose the result. A proposal waiting for
approval is always read back from the database, so the approve/reject step is
still there after a page refresh.
"""
import uuid
from datetime import date
from html import escape

import streamlit as st

from frontend import api_client as api
from frontend.views import agent_jobs
from frontend.views.components import (agent_trace, changes_list, hours, legend, session_rows, session_status,
                                       show_error, summary_line, validation_and_risks, week_calendar)
from frontend.views.theme import empty, html, label, note, page_header

JOB = "planner"


def _planner_thread() -> str:
    if "planner_thread" not in st.session_state:
        st.session_state["planner_thread"] = f"planner-{uuid.uuid4().hex[:8]}"
    return st.session_state["planner_thread"]


def _adopt_running_job() -> None:
    """After a page refresh, keep following a planner request that is still running."""
    if agent_jobs.running(JOB) or not st.session_state.get("llm_ready"):
        return
    try:
        for t in api.agent_threads():
            if t["thread_id"].startswith("planner-") and t.get("running_job_id"):
                st.session_state["planner_thread"] = t["thread_id"]
                agent_jobs.adopt(JOB, t["running_job_id"])
                return
    except api.ApiError:
        pass


def render():
    page_header("AI Study Planner",
                "The agent builds a schedule from your tasks and preferences, and checks it against every rule. "
                "Nothing changes until you approve it.")
    _adopt_running_job()
    try:
        current = api.current_schedule()
    except api.ApiError as exc:
        show_error(exc)
        return

    proposed, approved = current.get("proposed"), current.get("approved")
    st.write("")
    tab_plan, tab_active, tab_prio = st.tabs(["Proposal" + (" · waiting" if proposed else ""),
                                              "This week", "Priorities"])
    with tab_plan:
        _plan_tab(proposed)
    with tab_active:
        _active_tab(approved)
    with tab_prio:
        _priorities_tab()


# ---------------------------------------------------------------------------
def _generate_form(busy: bool, first: bool) -> None:
    llm = st.session_state.get("llm_ready")
    if first:
        label("Create a study plan", first=True)
    if not llm:
        html("<div class='meta' style='margin-bottom:8px'>Gemini is not configured, so the built-in scheduler "
             "is used (no AI explanation).</div>")
    with st.form("generate", border=False):
        c1, c2, c3 = st.columns([1.1, 3, 1.3], vertical_alignment="bottom")
        days = c1.number_input("Days to plan", 1, 14, 7)
        instructions = c2.text_input("Anything the agent should know?",
                                     placeholder="Optional, e.g. start with exam revision")
        go = c3.form_submit_button("Generate plan", type="primary", disabled=busy, use_container_width=True)
        holidays = st.toggle("Keep Indian public holidays free")
    if go and not busy:
        agent_jobs.start(JOB, lambda: api.generate_schedule_async(_planner_thread(), days, instructions, holidays))
        st.rerun()


def _plan_tab(proposed: dict | None) -> None:
    busy = agent_jobs.running(JOB)
    if busy:
        st.write("")
    agent_jobs.poll(JOB, "The agent is planning", "")
    if err := agent_jobs.take_error(JOB):
        show_error(err)

    result = agent_jobs.take_result(JOB)
    decided = (result or {}).get("proposed_schedule") or {}
    if not busy and decided.get("status") == "approved":
        note(f"Plan #{decided['id']} approved", "It is now your active plan (see This week).", "ok")
    elif not busy and decided.get("status") == "rejected":
        note(f"Plan #{decided['id']} rejected", "Your previous plan stays active.")
    if not busy and decided.get("status") in ("approved", "rejected"):
        st.write("")

    if not proposed:
        if not busy:
            _generate_form(busy, first=True)
        return

    # ---------------- Proposal: summary, then the decision, then the calendar ----------------
    label("Waiting for your approval", first=True)
    html(f"<div style='font-size:17px;color:var(--text)'>Plan #{proposed['id']} · "
         f"{proposed['start_date']} → {proposed['end_date']}</div>"
         f"<div class='meta' style='margin-top:4px'>{summary_line(proposed)}</div>")

    st.write("")
    if not proposed["validation_passed"]:
        note("This proposal can't be approved", "It did not pass validation. Generate a new plan.", "error")
    c_ok, c_no, c_fb = st.columns([1.1, 1, 4], vertical_alignment="bottom")
    if c_ok.button("Approve", type="primary", use_container_width=True,
                   disabled=busy or not proposed["validation_passed"],
                   help="Makes this your active plan and replaces the previous one."):
        _decide(proposed, True, "")
    if c_no.button("Reject", use_container_width=True, disabled=busy,
                   help="Your previous plan stays active. With feedback, the agent revises the plan."):
        _decide(proposed, False, st.session_state.get("reject_feedback", ""))
    c_fb.text_input("Feedback if you reject", key="reject_feedback", label_visibility="collapsed",
                    placeholder="Optional feedback if you reject, e.g. keep Sunday free")

    st.write("")
    st.write("")
    week_calendar(proposed)  # every session in a proposal is "proposed", so no legend is needed
    st.write("")
    validation_and_risks(proposed)

    st.write("")
    if result and (result.get("proposed_schedule") or {}).get("id") == proposed["id"] and result.get("reply"):
        with st.expander("The agent's explanation" if result.get("llm_used", True) else "Note"):
            with st.container(key="explanation"):
                st.markdown(result["reply"])
        agent_trace(result)
    if proposed.get("changes"):
        with st.expander("Changes from your current plan"):
            changes_list(proposed)
    with st.expander(f"Why each session was chosen ({len(proposed['entries'])})"):
        session_rows(proposed)
    if not busy:
        with st.expander("Generate a different plan"):
            _generate_form(busy, first=False)


def _decide(proposed: dict, approved: bool, feedback: str) -> None:
    sid = proposed["id"]
    agent_jobs.start(JOB, lambda: api.approve_schedule_async(
        approved, thread_id=proposed.get("thread_id"), schedule_id=sid, feedback=feedback))
    st.rerun()


# ---------------------------------------------------------------------------
def _active_tab(approved: dict | None) -> None:
    if not approved:
        st.write("")
        empty("No active plan yet. Approve a proposal to see it here.")
        return
    statuses = [session_status(e, "approved") for e in approved["entries"]]
    total_h = sum(e["duration_minutes"] for e in approved["entries"]) / 60
    missed = statuses.count("missed")
    st.write("")
    html(f"<div class='meta' style='margin-bottom:18px'>Plan #{approved['id']} · {approved['start_date']} → "
         f"{approved['end_date']} · {statuses.count('completed')} of {len(statuses)} sessions done · "
         f"{hours(total_h)} planned"
         + (f" · <span class='text-red'>{missed} missed</span>" if missed else "") + "</div>")
    legend(proposed=False)
    week_calendar(approved, start=max(date.today(), date.fromisoformat(approved["start_date"])))
    label("Sessions")
    html("<div class='small' style='margin-bottom:4px'>Tick sessions off as you go. Missed work stays in the "
         "task, so the next plan schedules it again.</div>")
    session_rows(approved, actions=True, key_prefix="plan", reasons=False)


def _priorities_tab() -> None:
    try:
        prios = api.priorities()
    except api.ApiError as exc:
        show_error(exc)
        return
    st.write("")
    html("<div class='meta'>Calculated in Python, not by the language model: "
         "<span style='color:var(--text-2)'>score = 100 × (0.40 urgency + 0.25 workload pressure + "
         "0.20 importance + 0.15 difficulty)</span></div>")
    if not prios:
        empty("No open tasks to rank.")
        return
    html("<div class='rows' style='margin-top:18px'>" + "".join(
        f"<div class='row' style='padding:12px 0' title='{escape(p['explanation'])}'><div class='row-rank'>{i}</div>"
        f"<div class='row-main'><div class='row-title' style='font-weight:400'>{escape(p['title'])}</div>"
        f"<div class='row-sub'>urgency {p['urgency']:.2f} · workload {p['workload_pressure']:.2f} · "
        f"importance {p['importance']:.2f} · difficulty {p['difficulty']:.2f}</div></div>"
        f"<div class='row-side'><span style='color:var(--text)'>{p['score']:.0f}</span>"
        f"<span class='meta'> · {p['level']}</span></div></div>" for i, p in enumerate(prios, 1)) + "</div>"
         "<div class='small' style='margin-top:10px'>Hover a task for the reasoning behind its score.</div>")
