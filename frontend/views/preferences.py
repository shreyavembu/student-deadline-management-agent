"""My Preferences: the constraints the scheduler must respect (stored in SQLite)."""
from datetime import date, datetime, time, timedelta
from html import escape

import streamlit as st

from frontend import api_client as api
from frontend.views.components import hours, show_error
from frontend.views.theme import empty, html, label, page_header

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

SETTINGS_CSS = """<style>
[class*="st-key-setting-"] { padding: 14px 0 6px; }
.set-name { font-size: 15px; font-weight: 500; color: var(--text); }
.set-desc { font-size: 13px; color: var(--muted); margin-top: 3px; max-width: 280px; line-height: 1.5; }
</style>"""


def _capacity(daily: float, start: time, end: time, session: int, brk: int, days: list) -> tuple[float, float]:
    """Rough weekly study capacity, using the same rule as backend/availability.py."""
    window = (datetime.combine(date.today(), end) - datetime.combine(date.today(), start)).total_seconds() / 3600
    per_day = min(daily, max(0.0, window) * session / (session + brk)) if session else 0.0
    return round(per_day * len(days), 1), round(per_day, 1)


def _setting(key: str, name: str, desc: str):
    """A settings row: name and description on the left, returns the right-hand column."""
    box = st.container(key=f"setting-{key}")
    left, right = box.columns([1.15, 2], gap="large")
    left.markdown(f"<div class='set-name'>{escape(name)}</div><div class='set-desc'>{escape(desc)}</div>",
                  unsafe_allow_html=True)
    return right


def render():
    try:
        p = api.get_preferences()
    except api.ApiError as exc:
        page_header("My Preferences")
        show_error(exc)
        return
    weekly, per_day = _capacity(p["daily_study_hours"], time.fromisoformat(p["study_start_time"]),
                                time.fromisoformat(p["study_end_time"]), p["session_minutes"], p["break_minutes"],
                                p["study_days"])
    page_header("My Preferences",
                f"Your plans can use about <b>{hours(weekly)} a week</b>: up to {hours(per_day)} on each of "
                f"{len(p['study_days'])} study day{'s' if len(p['study_days']) != 1 else ''}, between "
                f"{p['study_start_time'][:5]} and {p['study_end_time'][:5]}. Every schedule respects these settings.")
    if flash := st.session_state.pop("prefs_flash", None):
        st.toast(flash)
    html(SETTINGS_CSS)
    st.write("")

    with st.form("prefs", border=False):
        label("When you study", first=True)
        r = _setting("window", "Study window", "Sessions are only placed between these times.")
        c1, c2 = r.columns(2)
        start = c1.time_input("Start after", time.fromisoformat(p["study_start_time"]), step=900)
        end = c2.time_input("Finish by", time.fromisoformat(p["study_end_time"]), step=900)

        r = _setting("days", "Study days", "Days of the week you are available.")
        days = r.pills("Study days", WEEKDAYS, selection_mode="multi", default=p["study_days"],
                       format_func=lambda d: d[:3], label_visibility="collapsed")

        r = _setting("dates", "Unavailable dates", "Specific dates you can't study. Deselect a date to remove it.")
        current = [date.fromisoformat(d) for d in p["unavailable_dates"]]
        keep = r.multiselect("Currently unavailable", current, default=current,
                             format_func=lambda d: f"{d:%a} {d.day} {d:%b %Y}", placeholder="None")
        add_date = r.date_input("Add a date", value=None, min_value=date.today(), format="DD/MM/YYYY")

        label("How you study")
        r = _setting("limit", "Daily limit", "The most time the planner will schedule on one day.")
        daily = r.number_input("Hours per day", 0.5, 16.0, float(p["daily_study_hours"]), step=0.5)

        r = _setting("sessions", "Sessions", "Work is split into focused sessions with a break after each one.")
        c3, c4 = r.columns(2)
        session = c3.slider("Session length (min)", 15, 180, int(p["session_minutes"]), step=5)
        brk = c4.slider("Break (min)", 0, 60, int(p["break_minutes"]), step=5)

        st.write("")
        saved = st.form_submit_button("Save preferences", type="primary")

    if saved:
        if not days:
            st.error("Choose at least one study day.")
        elif end <= start:
            st.error("“Finish by” must be later than “Start after”.")
        else:
            dates = sorted(set(keep + ([add_date] if add_date else [])))
            payload = {"daily_study_hours": daily, "study_start_time": start.strftime("%H:%M"),
                       "study_end_time": end.strftime("%H:%M"), "study_days": days, "session_minutes": session,
                       "break_minutes": brk, "unavailable_dates": [d.isoformat() for d in dates]}
            try:
                api.save_preferences(payload)
                st.session_state["prefs_flash"] = "Preferences saved. Generate a new plan to apply them."
                st.rerun()
            except api.ApiError as exc:
                show_error(exc)

    label("Public holidays")
    html("<div class='meta'>Indian public holidays in the next 30 days, fetched live from an external holiday "
         "service. The agent can also check these when it plans.</div>")
    if st.button("Check holidays", type="tertiary"):
        try:
            st.session_state["holidays"] = api.holidays(
                date.today().isoformat(), (date.today() + timedelta(days=30)).isoformat())
        except api.ApiError as exc:
            show_error(exc)
    res = st.session_state.get("holidays")
    if res:
        if res.get("error"):
            st.warning(res["error"])
        elif not res["holidays"]:
            empty("No public holidays in the next 30 days.")
        else:
            html("<div class='rows'>" + "".join(
                f"<div class='row' style='padding:9px 0'><div class='row-time'>{date.fromisoformat(h['date']):%a %d %b}</div>"
                f"<div class='row-main'><div class='row-title' style='font-weight:400'>{escape(h['name'])}</div></div></div>"
                for h in res["holidays"]) + f"</div><div class='small' style='margin-top:6px'>Source: "
                f"{escape(res['source'] or '')}</div>")

    _technical_details()


def _technical_details() -> None:
    """Connection diagnostics, kept out of the student's way (formerly in the sidebar)."""
    st.write("")
    st.write("")
    h = st.session_state.get("health") or {}
    with st.expander("Technical details"):
        if h.get("llm_configured"):
            fallbacks = ", ".join(h.get("llm_fallback_models") or []) or "none"
            llm = f"Gemini model {h.get('llm_model')} · fallbacks: {fallbacks}"
        else:
            llm = "Gemini is not configured (add GOOGLE_API_KEY to .env and restart with ./start.sh)"
        html("<div class='meta' style='line-height:1.9'>"
             f"<div>Backend: {'connected' if h else 'not answering'}</div><div>{escape(llm)}</div>"
             f"<div>Agent time budget per request: {h.get('agent_turn_budget_seconds', '?')} s</div></div>")
