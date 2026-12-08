"""Chat with the agent. Each conversation has a thread_id (LangGraph checkpointing),
so history survives page refreshes and backend restarts.

Messages are sent as background jobs (agent_jobs.py): the page shows a quiet
loading line while Gemini works, the input is disabled to prevent double
submissions, and the reply is read back from the saved conversation, so it
cannot be lost by a Streamlit re-render.
"""
import uuid
from collections import Counter

import streamlit as st

from frontend import api_client as api
from frontend.views import agent_jobs
from frontend.views.components import (agent_trace, legend, show_error, summary_line, validation_and_risks,
                                       week_calendar)
from frontend.views.theme import html, note, page_header

EXAMPLES = [
    "What should I work on today?",
    "Which assignment is most urgent, and why?",
    "Create a study plan for this week.",
    "I couldn't finish my Machine Learning assignment today. I need another three hours.",
    "My presentation deadline has moved to next Monday.",
    "I have a new assignment due next Monday.",
    "How much of my workload have I completed?",
]

CHAT_CSS = """<style>
.st-key-examples .stButton button { justify-content: flex-start; padding: 6px 0; min-height: 0; }
.st-key-examples .stButton button p { font-size: 15px; color: var(--text-2); }
.st-key-examples .stButton button:hover p { color: var(--text); }
.st-key-approval { border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); padding: 18px 0 10px; margin: 8px 0; }
</style>"""


def _key(thread: str) -> str:
    return f"chat:{thread}"


def _new_thread() -> str:
    return "chat-" + uuid.uuid4().hex[:6]


def _send(thread: str, text: str) -> None:
    key = _key(thread)
    if agent_jobs.running(key):
        return  # never submit twice while the agent is busy
    st.session_state[f"{key}:prompt"] = text
    st.session_state.pop(f"{key}:result", None)
    agent_jobs.start(key, lambda: api.run_agent_async(text, thread))
    st.rerun()


def _queue(text: str) -> None:
    st.session_state["chat_queued"] = text


def render():
    if not st.session_state.get("llm_ready"):
        page_header("Chat with Agent")
        st.write("")
        note("The conversational agent needs Gemini",
             "Add GOOGLE_API_KEY to the .env file and restart with ./start.sh. Tasks, preferences and the "
             "planner's built-in scheduler still work.", "warn")
        return
    try:
        threads = api.agent_threads()
    except api.ApiError as exc:
        page_header("Chat with Agent")
        show_error(exc)
        return

    # Pick the conversation: the one already open, else the most recent, else a new one.
    if "chat_thread" not in st.session_state:
        st.session_state["chat_thread"] = threads[0]["thread_id"] if threads else _new_thread()
    thread = st.session_state["chat_thread"]
    key = _key(thread)
    for t in threads:  # keep following a reply that was still running before a refresh
        if t["thread_id"] == thread and t.get("running_job_id"):
            agent_jobs.adopt(key, t["running_job_id"])
    busy = agent_jobs.running(key)

    html(CHAT_CSS)
    head, sel, new = st.columns([3, 2.2, 0.7], vertical_alignment="center")
    with head:
        page_header("Chat with Agent")
    with sel:
        _thread_selector(threads, thread, busy)
    with new:
        st.button("New", icon=":material/add:", type="tertiary", disabled=busy, help="Start a new conversation",
                  on_click=_start_new_thread)
    st.write("")
    st.write("")
    _conversation(thread, key, busy)

    prompt = st.chat_input("The agent is working…" if busy else "Ask about your deadlines, plans or progress",
                           disabled=busy)
    if prompt and prompt.strip():
        _send(thread, prompt.strip())


def _start_new_thread() -> None:
    st.session_state["chat_thread"] = _new_thread()


def _select_thread() -> None:
    st.session_state["chat_thread"] = st.session_state["thread_select"]


def _thread_selector(threads: list[dict], current: str, busy: bool) -> None:
    """Conversation picker. One stable widget key, kept in sync with chat_thread
    before it is drawn; changes arrive through the on_change callback."""
    ids = [t["thread_id"] for t in threads]
    # Streamlit matches the selected option by its label, so every label must be unique
    # and must not change between reruns (a label that changed, e.g. "· plan waiting"
    # appearing, made the picker jump to another conversation with the same title).
    base = {t["thread_id"]: (t["title"] or "(empty)")[:48] for t in threads}
    counts = Counter(base.values())
    titles = {tid: f"{b} ({tid.split('-')[-1][:4]})" if counts[b] > 1 else b for tid, b in base.items()}
    if current not in ids:
        ids = [current] + ids
        titles[current] = "New conversation"
    st.session_state["thread_select"] = current
    st.selectbox("Conversation", ids, format_func=lambda i: titles.get(i, i), label_visibility="collapsed",
                 disabled=busy, key="thread_select", on_change=_select_thread)


def _conversation(thread: str, key: str, busy: bool) -> None:
    try:
        history = [m for m in api.agent_history(thread) if m["role"] != "tool"]
        pending = api.agent_pending(thread)
    except api.ApiError as exc:
        show_error(exc)
        return

    for m in history:
        with st.chat_message(m["role"], avatar=":material/auto_awesome:" if m["role"] == "assistant" else None):
            st.markdown(m["content"])

    prompt = st.session_state.get(f"{key}:prompt")
    if busy:
        last_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), None)
        if prompt and prompt != last_user:  # not saved by the backend yet: show it anyway
            with st.chat_message("user"):
                st.markdown(prompt)
        with st.chat_message("assistant", avatar=":material/auto_awesome:"):
            agent_jobs.poll(key, "Thinking", "")

    if err := agent_jobs.take_error(key):
        show_error(err)
        if prompt and st.button("Try again", icon=":material/refresh:", key=f"retry-{thread}", type="tertiary"):
            _send(thread, prompt)

    result = agent_jobs.take_result(key)
    if result and result.get("thread_id") == thread and not busy:
        agent_trace(result)

    if pending.get("awaiting_approval") and not busy:
        _approval(thread, key, pending["schedule_id"], result)

    if not busy and not history:
        html("<div class='meta' style='margin:28px 0 6px'>Try asking</div>")
        with st.container(key="examples"):
            for i, ex in enumerate(EXAMPLES):
                st.button(ex, key=f"ex-{thread}-{i}", type="tertiary", on_click=_queue, args=(ex,))
    elif not busy:
        with st.expander("Example questions"):
            for i, ex in enumerate(EXAMPLES):
                st.button(ex, key=f"ex-{thread}-{i}", type="tertiary", on_click=_queue, args=(ex,))
    if (queued := st.session_state.pop("chat_queued", None)) and not busy:
        _send(thread, queued)


def _approval(thread: str, key: str, schedule_id: int, result: dict | None) -> None:
    schedule = None
    if result and (result.get("proposed_schedule") or {}).get("id") == schedule_id:
        schedule = result["proposed_schedule"]
    else:
        try:
            proposed = api.current_schedule().get("proposed")
            schedule = proposed if proposed and proposed["id"] == schedule_id else None
        except api.ApiError:
            schedule = None

    st.write("")
    with st.container(key="approval"):
        html(f"<div style='font-size:15px;font-weight:500'>Plan #{schedule_id} is waiting for your decision</div>"
             + (f"<div class='meta' style='margin-top:2px'>{summary_line(schedule)}</div>" if schedule else ""))
        if schedule:
            validation_and_risks(schedule)
            with st.expander("Week view"):
                legend()
                week_calendar(schedule)
        c_ok, c_no, c_fb = st.columns([1.1, 1, 4], vertical_alignment="bottom")
        fb = c_fb.text_input("Feedback if you reject", key=f"fb-{thread}", label_visibility="collapsed",
                             placeholder="Optional feedback if you reject, e.g. keep Sunday free")
        if c_ok.button("Approve", type="primary", key=f"ap-{thread}", use_container_width=True):
            st.session_state.pop(f"{key}:prompt", None)
            agent_jobs.start(key, lambda: api.approve_schedule_async(True, thread_id=thread, schedule_id=schedule_id))
            st.rerun()
        if c_no.button("Reject", key=f"rj-{thread}", use_container_width=True):
            st.session_state.pop(f"{key}:prompt", None)
            agent_jobs.start(key, lambda: api.approve_schedule_async(False, thread_id=thread, schedule_id=schedule_id,
                                                                    feedback=fb))
            st.rerun()
