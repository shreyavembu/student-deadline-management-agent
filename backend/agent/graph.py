"""The LangGraph workflow: an explicit, state-based single agent.

    START
      |
  understand  - LLM structured output classifies the request (RequestAnalysis)
      |
   retrieve   - loads tasks, preferences, current schedule, recent events from SQLite
      |
     plan  <-----------------------------------------------+
      |  (conditional: what did the LLM decide?)            |
      |-- tool calls ------------> execute_tools            |
      |                              | (conditional)        |
      |                              |-- other tools -------+
      |                              |-- schedule created --> review
      |                                                         | (conditional)
      |                                                         |-- valid: explain ---> plan
      |                                                         |-- invalid: replan --> plan
      |                                                         |-- limit reached ----> finalize
      |-- valid schedule awaiting decision --> human_approval (interrupt)
      |                                          |-- approved / rejected --> finalize
      |                                          |-- rejected + feedback --> plan
      |-- plain answer --------> finalize --> END

Memory:
  * Conversation memory  = `messages` in this state, saved per thread_id by the checkpointer.
  * Short-term memory    = the other state fields (intent, context, schedule id, validation
                           errors, iteration counters), reset at the start of each turn.
  * Persistent memory    = SQLite application database (tasks, preferences, schedules, events).
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Annotated, Literal, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage, trim_messages
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from backend import config, repository
from backend.agent.prompts import AGENT_PROMPT, REVIEW_FEEDBACK_TEMPLATE, UNDERSTAND_PROMPT
from backend.agent.tools import ALL_TOOLS, TOOLS_BY_NAME
from backend.models import RequestAnalysis
from backend.scheduler import validate_schedule

log = logging.getLogger("student_agent")


class AgentState(TypedDict, total=False):
    # Conversation memory (appended to, never overwritten, thanks to add_messages).
    messages: Annotated[list[AnyMessage], add_messages]
    # Short-term planning state for the current turn.
    intent: str
    request_summary: str
    needs_schedule: bool
    context: str
    iterations: int
    replans: int
    proposed_schedule_id: Optional[int]
    schedule_valid: Optional[bool]
    validation_errors: list[str]
    review_feedback: str
    approval: Optional[str]


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def message_text(message) -> str:
    """Gemini may return content as a list of parts; flatten it to plain text."""
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and part.get("type") == "text":
            parts.append(part.get("text", ""))
    return "".join(parts)


def last_human_text(messages) -> str:
    for m in reversed(messages):
        if isinstance(m, HumanMessage):
            return message_text(m)
    return ""


def heuristic_analysis(text: str) -> RequestAnalysis:
    """Keyword fallback used only if the LLM classification call fails."""
    t = text.lower()
    rules = [
        ("reschedule", ["couldn't", "could not", "didn't finish", "moved", "postponed", "extend",
                        "reschedule", "more hours", "another"]),
        ("create_schedule", ["schedule", "study plan", "plan for", "timetable"]),
        ("add_task", ["new assignment", "new exam", "new task", "i have a new", "add "]),
        ("complete_task", ["finished", "completed", "done with", "submitted"]),
        ("progress", ["progress", "how much", "completed so far"]),
        ("explain", ["why"]),
        ("prioritise", ["urgent", "priority", "prioritise", "prioritize", "most important"]),
        ("query_tasks", ["work on", "today", "deadline", "tasks"]),
    ]
    for intent, words in rules:
        if any(w in t for w in words):
            return RequestAnalysis(intent=intent, summary=text[:200],
                                   needs_schedule=intent in ("create_schedule", "reschedule"))
    return RequestAnalysis(intent="general", summary=text[:200], needs_schedule=False)


def build_calendar(now: datetime, days: int = 14) -> str:
    lines = []
    for i in range(days):
        d = now.date() + timedelta(days=i)
        tag = " (today)" if i == 0 else " (tomorrow)" if i == 1 else ""
        lines.append(f"{d:%A} {d.isoformat()}{tag}")
    return "; ".join(lines)


def build_context(now: datetime) -> str:
    """Compact text snapshot of the database for the system prompt."""
    tasks = repository.list_tasks()
    prefs = repository.get_preferences()
    lines = ["Pending tasks (id | title | type | deadline | remaining/estimated h | importance | difficulty):"]
    pending = [t for t in tasks if t.status == "pending"]
    for t in pending:
        flag = " | OVERDUE" if t.is_overdue else ""
        lines.append(f"- {t.id} | {t.title} | {t.task_type} | {t.deadline:%a %Y-%m-%d %H:%M} | "
                     f"{t.remaining_hours:g}/{t.estimated_hours:g}h | {t.importance} | {t.difficulty}{flag}")
    if not pending:
        lines.append("- (none)")
    done = [t.title for t in tasks if t.status == "completed"]
    lines.append(f"Completed tasks: {', '.join(done) if done else 'none'}")
    lines.append(
        f"Preferences: {prefs.daily_study_hours:g}h/day, window {prefs.study_start_time:%H:%M}-"
        f"{prefs.study_end_time:%H:%M}, days {', '.join(d[:3] for d in prefs.study_days)}, "
        f"{prefs.session_minutes}-min sessions, {prefs.break_minutes}-min breaks, unavailable: "
        f"{', '.join(str(d) for d in prefs.unavailable_dates) or 'none'}")
    approved = repository.get_latest_schedule("approved")
    if approved:
        today = [e for e in approved.entries if e.date == now.date()]
        lines.append(f"Current approved schedule: #{approved.id} ({approved.start_date} to {approved.end_date}), "
                     f"{len(approved.entries)} sessions; today: "
                     + ("; ".join(f"{e.start_time:%H:%M}-{e.end_time:%H:%M} {e.task_title} [{e.status}]"
                                  for e in today) or "no sessions"))
    else:
        lines.append("Current approved schedule: none")
    events = repository.recent_events(5)
    if events:
        lines.append("Recent changes (persistent memory): "
                     + " | ".join(f"{e.created_at:%d %b %H:%M} {e.details}" for e in events))
    return "\n".join(lines)


class LLMUnavailableError(RuntimeError):
    """Every configured model failed (quota exhausted, overloaded, ...)."""


def _model_name(model) -> str:
    return getattr(model, "model", None) or getattr(model, "_llm_type", type(model).__name__)


def _short_error(exc: Exception) -> str:
    text = str(exc)
    for marker, label in (("RESOURCE_EXHAUSTED", "429 quota exhausted"), ("UNAVAILABLE", "503 overloaded"),
                          ("NOT_FOUND", "404 model not available"), ("DEADLINE_EXCEEDED", "504 timeout")):
        if marker in text:
            return label
    return f"{type(exc).__name__}: {text[:150]}"


# How long a model is skipped after a provider error. A free-tier daily quota (429)
# lasts hours, so we skip that model for longer than a temporary overload (503).
COOLDOWN_SECONDS = {
    "429 quota exhausted": config.MODEL_COOLDOWN_QUOTA_SECONDS,
    "503 overloaded": config.MODEL_COOLDOWN_OVERLOAD_SECONDS,
    "504 timeout": config.MODEL_COOLDOWN_OVERLOAD_SECONDS,
    "404 model not available": 3600,
}


class ModelRouter:
    """Calls the main model, then each fallback model, in order.

    * Cool-down: a model that just failed with a provider error (429/503/504/404)
      is skipped for a while, so the next planning step in the same request does
      not waste time on a model we already know is unavailable.
    * Time budget: no new model call is started after the request's deadline, so
      the API always answers before the frontend gives up waiting.
    * No infinite retries: each model is tried at most once per call.
    """

    def __init__(self, names: list[str]):
        self.names = names
        self._cool_until: dict[int, float] = {}  # model position -> time.monotonic() deadline

    def available(self) -> list[int]:
        now = time.monotonic()
        ready = [i for i in range(len(self.names)) if self._cool_until.get(i, 0) <= now]
        # If every model is cooling down, try them all anyway rather than refusing.
        return ready or list(range(len(self.names)))

    def invoke(self, runnables: list, payload, deadline: Optional[float] = None):
        failures = [f"{self.names[i]}: skipped (recent provider error)"
                    for i in range(len(runnables)) if i not in self.available()]
        for i in self.available():
            if deadline is not None and time.monotonic() >= deadline:
                failures.append("time budget for this request used up")
                break
            name, runnable = runnables[i]
            try:
                result = runnable.invoke(payload)
                self._cool_until.pop(i, None)
                return result
            except Exception as exc:
                reason = _short_error(exc)
                failures.append(f"{name}: {reason}")
                if reason in COOLDOWN_SECONDS:
                    self._cool_until[i] = time.monotonic() + COOLDOWN_SECONDS[reason]
                log.warning("LLM call failed on %s (%s); trying next model", name, reason)
        raise LLMUnavailableError("All configured Gemini models failed - " + "; ".join(failures))


def _deadline(config) -> Optional[float]:
    """Per-request deadline (time.monotonic()) put in the run config by StudyAgent."""
    return ((config or {}).get("configurable") or {}).get("deadline")


def _history_window(messages: list) -> list:
    """Conversation memory window: keep the whole current turn and a trimmed
    tail of earlier turns (always starting on a human message so tool-call /
    tool-result pairs are never split)."""
    last_human = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=0)
    earlier, current = messages[:last_human], messages[last_human:]
    if earlier:
        earlier = trim_messages(earlier, max_tokens=config.CONVERSATION_WINDOW, token_counter=len,
                                strategy="last", start_on="human", include_system=False)
    return list(earlier) + list(current)


# --------------------------------------------------------------------------
# Graph construction
# --------------------------------------------------------------------------
def build_graph(llm, checkpointer=None, max_iterations: int = None, max_replans: int = None,
                fallback_llms: Optional[list] = None):
    """Compile the agent graph. `llm` is any LangChain chat model that supports
    bind_tools and with_structured_output (Gemini in production, a scripted
    fake model in the automated tests). `fallback_llms` are tried in order if
    a call to the main model raises (LangChain with_fallbacks)."""
    max_iterations = max_iterations or config.MAX_AGENT_ITERATIONS
    max_replans = max_replans if max_replans is not None else config.MAX_REPLANS
    # The main model first, then the fallbacks. We loop over them ourselves (instead of
    # LangChain's with_fallbacks) so we can report *why* each model failed.
    models = [llm] + list(fallback_llms or [])
    planners = [(_model_name(m), m.bind_tools(ALL_TOOLS)) for m in models]
    classifiers = [(_model_name(m), UNDERSTAND_PROMPT | m.with_structured_output(RequestAnalysis))
                   for m in models]
    router = ModelRouter([name for name, _ in planners])

    # ---- Node 1: understand ------------------------------------------------
    def understand(state: AgentState, config=None) -> dict:
        text = last_human_text(state["messages"])
        try:
            analysis = router.invoke(
                classifiers, {"message": text, "today": f"{datetime.now():%A %Y-%m-%d}"},
                deadline=_deadline(config))
            if not isinstance(analysis, RequestAnalysis):
                analysis = RequestAnalysis.model_validate(analysis)
        except Exception:  # every model failed (network/quota/parse): fall back to keywords
            analysis = heuristic_analysis(text)
        # Reset short-term (per-turn) memory.
        return {
            "intent": analysis.intent, "request_summary": analysis.summary,
            "needs_schedule": analysis.needs_schedule, "iterations": 0, "replans": 0,
            "proposed_schedule_id": None, "schedule_valid": None, "validation_errors": [],
            "review_feedback": "", "approval": None,
        }

    # ---- Node 2: retrieve --------------------------------------------------
    def retrieve(state: AgentState) -> dict:
        return {"context": build_context(datetime.now())}

    # ---- Node 3: plan (LLM decides the next action) ------------------------
    def plan(state: AgentState, config=None) -> dict:
        now = datetime.now()
        prompt = AGENT_PROMPT.invoke({
            "today": f"{now:%A %d %B %Y, %H:%M}",
            "calendar": build_calendar(now),
            "intent": state.get("intent", "general"),
            "summary": state.get("request_summary", ""),
            "context": state.get("context", ""),
            "review_feedback": state.get("review_feedback", ""),
            "messages": _history_window(state["messages"]),
        })
        response = router.invoke(planners, prompt, deadline=_deadline(config))
        return {"messages": [response], "iterations": state.get("iterations", 0) + 1}

    def route_after_plan(state: AgentState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            if state.get("iterations", 0) >= max_iterations:
                return "finalize"  # iteration limit: stop the loop
            return "execute_tools"
        if state.get("proposed_schedule_id") and state.get("schedule_valid") and not state.get("approval"):
            return "human_approval"
        return "finalize"

    # ---- Node 4: execute_tools ---------------------------------------------
    def execute_tools(state: AgentState, config=None) -> dict:
        """Validate and execute every tool call proposed by the model.
        Errors are returned to the model as ToolMessages so it can correct itself."""
        last = state["messages"][-1]
        results, update = [], {}
        for call in last.tool_calls:
            name, args = call["name"], call.get("args") or {}
            tool = TOOLS_BY_NAME.get(name)
            status = "success"
            if tool is None:
                content, status = f"Error: unknown tool '{name}'.", "error"
            else:
                try:
                    content = tool.invoke(args, config=config)
                except ValidationError as exc:
                    errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
                    content, status = f"Error: invalid arguments for {name}: {errs}", "error"
                except (LookupError, ValueError) as exc:
                    content, status = f"Error: {exc}", "error"
                except Exception as exc:  # never crash the graph because of one tool
                    content, status = f"Error: {name} failed ({type(exc).__name__}: {exc})", "error"
            if name == "create_study_schedule" and status == "success":
                update.update(proposed_schedule_id=json.loads(content)["schedule_id"],
                              schedule_valid=None, approval=None)
            results.append(ToolMessage(content=str(content), tool_call_id=call["id"], name=name, status=status))
        update["messages"] = results
        return update

    def route_after_tools(state: AgentState) -> str:
        for m in reversed(state["messages"]):
            if not isinstance(m, ToolMessage):
                break
            if m.name == "create_study_schedule" and m.status != "error":
                return "review"
        return "plan"

    # ---- Node 5: review (deterministic validation) ---------------------------
    def review(state: AgentState) -> dict:
        schedule_id = state["proposed_schedule_id"]
        schedule = repository.get_schedule(schedule_id)
        errors = validate_schedule(schedule, repository.list_tasks(), repository.get_preferences(),
                                   datetime.now())
        repository.update_schedule_validation(schedule_id, not errors, errors)
        if not errors:
            return {"schedule_valid": True, "validation_errors": [], "review_feedback": ""}
        replans = state.get("replans", 0) + 1
        repository.log_event("schedule_invalid",
                             f"Schedule #{schedule_id} failed validation ({len(errors)} problem(s)).")
        return {
            "schedule_valid": False, "validation_errors": errors, "replans": replans,
            "review_feedback": REVIEW_FEEDBACK_TEMPLATE.format(
                errors="\n".join(f"- {e}" for e in errors[:10]),
                attempt=replans, max_attempts=max_replans),
        }

    def route_after_review(state: AgentState) -> str:
        if state.get("schedule_valid"):
            return "explain"
        if state.get("replans", 0) <= max_replans and state.get("iterations", 0) < max_iterations:
            return "replan"
        return "give_up"

    # ---- Node 6: human_approval (interrupt / resume) -------------------------
    def human_approval(state: AgentState) -> Command[Literal["plan", "finalize"]]:
        schedule_id = state["proposed_schedule_id"]
        # Execution pauses here. The API returns 'awaiting_approval' to the UI and
        # the graph resumes when POST /schedule/approve sends Command(resume=...).
        decision = interrupt({"type": "schedule_approval", "schedule_id": schedule_id,
                              "question": f"Approve study schedule #{schedule_id}?"})
        approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
        feedback = (decision.get("feedback") or "").strip() if isinstance(decision, dict) else ""

        if approved:
            repository.set_schedule_status(schedule_id, "approved")
            repository.log_event("schedule_approved", f"Student approved schedule #{schedule_id}.")
            msg = AIMessage(content=f"Schedule #{schedule_id} approved and saved. "
                                    "It is now your active study plan.")
            return Command(goto="finalize", update={"approval": "approved", "messages": [msg]})

        repository.set_schedule_status(schedule_id, "rejected")
        repository.log_event("schedule_rejected", f"Student rejected schedule #{schedule_id}."
                             + (f" Feedback: {feedback}" if feedback else ""))
        if feedback and state.get("iterations", 0) < max_iterations:
            note = HumanMessage(content=f"I rejected schedule #{schedule_id}. My feedback: {feedback}. "
                                        "Please make the needed changes and create a revised schedule.")
            return Command(goto="plan", update={"approval": None, "proposed_schedule_id": None,
                                                "schedule_valid": None, "messages": [note]})
        msg = AIMessage(content=f"Schedule #{schedule_id} was rejected, so your previous plan stays active. "
                                "Tell me what you would like changed and I will revise it.")
        return Command(goto="finalize", update={"approval": "rejected", "messages": [msg]})

    # ---- Node 7: finalize ------------------------------------------------------
    def finalize(state: AgentState) -> dict:
        """Make sure the conversation ends with a proper assistant message."""
        last = state["messages"][-1]
        extra = []
        if isinstance(last, AIMessage) and last.tool_calls:
            # Iteration limit reached with tool calls still pending: close them so
            # the stored conversation stays valid for the next turn.
            extra += [ToolMessage(content="Not executed: step limit reached.", tool_call_id=c["id"],
                                  name=c["name"], status="error") for c in last.tool_calls]
            extra.append(AIMessage(content="I reached my step limit for this request before finishing. "
                                           "Please try again or ask a more specific question."))
        elif isinstance(last, ToolMessage):
            errors = state.get("validation_errors") or []
            extra.append(AIMessage(
                content="I could not produce a schedule that passes validation within the retry limit. "
                        "Problems found:\n" + "\n".join(f"- {e}" for e in errors[:10])))
        return {"messages": extra} if extra else {}

    # ---- Wiring ------------------------------------------------------------------
    graph = StateGraph(AgentState)
    graph.add_node("understand", understand)
    graph.add_node("retrieve", retrieve)
    graph.add_node("plan", plan)
    graph.add_node("execute_tools", execute_tools)
    graph.add_node("review", review)
    graph.add_node("human_approval", human_approval)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "understand")          # fixed edges
    graph.add_edge("understand", "retrieve")
    graph.add_edge("retrieve", "plan")
    graph.add_conditional_edges("plan", route_after_plan,
                                ["execute_tools", "human_approval", "finalize"])
    graph.add_conditional_edges("execute_tools", route_after_tools, ["review", "plan"])
    graph.add_conditional_edges("review", route_after_review,
                                {"explain": "plan", "replan": "plan", "give_up": "finalize"})
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)
