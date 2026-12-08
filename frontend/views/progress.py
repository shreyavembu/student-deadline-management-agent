"""Progress: what is done, effort per task, study time per day, plan history, activity log."""
from collections import Counter, defaultdict
from datetime import date, datetime
from html import escape

import altair as alt
import streamlit as st

from frontend import api_client as api
from frontend.views.components import hours, session_status, show_error
from frontend.views.theme import empty, figures, html, label, meter, page_header

# Muted status colours (validated for colour-blind separation and contrast on the ivory background).
STATUS_COLORS = {"Done": "#3F8F67", "Planned": "#8580CC", "Missed": "#B5554C"}
EVENT_LABELS = {
    "task_added": "Task added", "task_updated": "Task updated", "task_completed": "Task completed",
    "task_deleted": "Task deleted", "schedule_proposed": "Plan proposed", "schedule_approved": "Plan approved",
    "schedule_rejected": "Plan rejected", "schedule_invalid": "Plan failed review",
    "preferences_updated": "Preferences", "session_completed": "Session done",
    "session_missed": "Session missed", "session_pending": "Session reset",
}
PLAN_TONE = {"approved": "text-green", "proposed": "text-amber", "invalid": "text-red"}  # others: muted


def render():
    try:
        tasks = api.list_tasks()
        schedules = api.list_schedules(30)
        events = api.events(25)
        current = api.current_schedule()
    except api.ApiError as exc:
        page_header("Progress")
        show_error(exc)
        return

    est = sum(t["estimated_hours"] for t in tasks)
    left = sum(t["remaining_hours"] for t in tasks if t["status"] == "pending")
    done_tasks = sum(t["status"] == "completed" for t in tasks)
    sessions = [e for s in schedules if s["status"] in ("approved", "superseded") for e in s["entries"]]
    counts = Counter(e["status"] for e in sessions)
    studied = sum(e["duration_minutes"] for e in sessions if e["status"] == "completed") / 60
    pct = (est - left) / est * 100 if est else 0

    page_header("Progress", f"<b>{pct:.0f}%</b> of your estimated work is done: {hours(est - left)} of {hours(est)}.")
    st.write("")
    figures([(f"{done_tasks} of {len(tasks)}", "tasks complete"), (hours(studied), "studied in sessions"),
             (counts.get("missed", 0), "sessions missed")])

    label("Effort by task")
    if not tasks:
        empty("No tasks yet.")
    else:
        html("<div class='rows'>" + "".join(_effort_row(t) for t in sorted(tasks, key=lambda t: t["deadline"]))
             + "</div>")

    # Details stay available but folded away, so the page shows one visualisation at a time.
    st.write("")
    st.write("")
    approved = current.get("approved")
    with st.expander("Study time per day"):
        if not approved:
            empty("Approve a study plan to track study time here.")
        else:
            _daily_chart(approved)

    with st.expander(f"Plan history ({len(schedules)})"):
        if not schedules:
            empty("No plans yet.")
        else:
            html("<div class='rows'>" + "".join(
                f"<div class='row' style='padding:10px 0'><div class='row-rank' style='width:34px'>#{s['id']}</div>"
                f"<div class='row-main'><div class='row-title' style='font-weight:400'>{s['start_date']} → {s['end_date']}</div>"
                f"<div class='row-sub'>{len(s['entries'])} sessions · "
                f"{hours(sum(e['duration_minutes'] for e in s['entries']) / 60)}"
                f"{' · at risk: ' + escape(', '.join(a['title'] for a in s['at_risk'])) if s['at_risk'] else ''}</div></div>"
                f"<div class='row-side {PLAN_TONE.get(s['status'], 'meta')}'>{s['status'].capitalize()}</div></div>"
                for s in schedules[:10]) + "</div>")

    with st.expander("Activity log"):
        html("<div class='small' style='margin-bottom:8px'>A permanent log of changes. The agent reads the latest "
             "entries at the start of every request, so it remembers what changed.</div>")
        if not events:
            empty("No activity yet.")
        else:
            html("<div class='rows'>" + "".join(
                f"<div class='row' style='padding:8px 0'><div class='row-time' style='width:104px'>"
                f"{datetime.fromisoformat(e['created_at']):%d %b, %H:%M}</div><div class='row-main'>"
                f"<div class='row-sub wrap' style='color:var(--text-2);margin:0'>{escape(e['details'])}</div></div>"
                f"<div class='row-side meta'>{EVENT_LABELS.get(e['event_type'], e['event_type'].replace('_', ' '))}</div></div>"
                for e in events[:15]) + "</div>")


def _effort_row(t: dict) -> str:
    done = t["status"] == "completed"
    frac = 1.0 if done else max(0.0, 1 - t["remaining_hours"] / t["estimated_hours"])
    fig = "done" if done else f"{hours(t['estimated_hours'] - t['remaining_hours'])} / {hours(t['estimated_hours'])}"
    return (f"<div class='meter-row'><div class='name' title='{escape(t['title'])}'>{escape(t['title'])}</div>"
            f"{meter(frac)}<div class='fig2'>{fig}</div></div>")


def _daily_chart(schedule: dict) -> None:
    """Thin stacked bars: hours per day in the active plan, split by session status."""
    agg = defaultdict(float)
    for e in schedule["entries"]:
        status = {"completed": "Done", "missed": "Missed"}.get(session_status(e, "approved"), "Planned")
        agg[(e["date"], status)] += e["duration_minutes"] / 60
    data = [{"Day": date.fromisoformat(d).strftime("%a %d"), "date": d, "Status": s, "Hours": round(h, 2)}
            for (d, s), h in sorted(agg.items())]
    order = list(STATUS_COLORS)
    chart = (
        alt.Chart(alt.Data(values=data))
        .mark_bar(cornerRadiusEnd=3, size=14, stroke="#FAFAF8", strokeWidth=2)
        .encode(
            x=alt.X("Day:N", sort=alt.SortField("date"), title=None,
                    axis=alt.Axis(labelAngle=0, labelColor="#858585", domainColor="#EAEAEA", ticks=False,
                                  labelPadding=8)),
            y=alt.Y("sum(Hours):Q", title=None, axis=alt.Axis(grid=True, gridColor="#F0F0EE", domain=False,
                                                                 ticks=False, tickCount=4, labelColor="#B4B4B4")),
            color=alt.Color("Status:N", scale=alt.Scale(domain=order, range=[STATUS_COLORS[s] for s in order]),
                            legend=alt.Legend(orient="top", title=None, labelColor="#55565A", symbolType="square",
                                              symbolSize=60, labelFontSize=12)),
            order=alt.Order("order:Q"),
            tooltip=[alt.Tooltip("Day:N"), alt.Tooltip("Status:N"), alt.Tooltip("Hours:Q", format=".1f")],
        )
        .transform_calculate(order=f"indexof({order}, datum.Status)")
        .properties(height=180, background="transparent")
        .configure_view(strokeWidth=0)
        .configure(font="Geist, Inter, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif")
    )
    st.altair_chart(chart, use_container_width=True)
    html(f"<div class='small'>Hours per day in plan #{schedule['id']}; hover a bar for details.</div>")
