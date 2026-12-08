"""StudyAgent: a thin wrapper that runs the compiled graph for the API.

It turns graph execution into an AgentResponse: the final reply, whether the
graph is paused for approval, the proposed schedule and a readable trace of
which nodes ran and which tools were called (useful for the demo/viva).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Optional

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from backend import config, repository
from backend.agent.graph import build_graph, message_text
from backend.models import AgentResponse, ChatMessage, TraceStep


class NoPendingApprovalError(RuntimeError):
    pass


class ThreadBusyError(RuntimeError):
    """Another request is already running on this conversation thread."""


def create_checkpointer(path=None):
    """SQLite checkpointer: conversation state survives backend restarts."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = path or config.CHECKPOINT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False because FastAPI runs sync endpoints in a thread pool;
    # SqliteSaver serialises access with its own lock.
    conn = sqlite3.connect(str(path), check_same_thread=False)
    return SqliteSaver(conn)


class StudyAgent:
    def __init__(self, llm, checkpointer, turn_budget_seconds: Optional[float] = None, **graph_kwargs):
        self.graph = build_graph(llm, checkpointer, **graph_kwargs)
        self.turn_budget = turn_budget_seconds or config.AGENT_TURN_BUDGET_SECONDS
        # One lock per conversation thread: two requests must never run the same
        # thread at the same time (they would interleave messages in the checkpoint).
        self._thread_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    @staticmethod
    def _config(thread_id: str, deadline: Optional[float] = None) -> dict:
        configurable = {"thread_id": thread_id}
        if deadline is not None:
            configurable["deadline"] = deadline  # read by the model router (graph.py)
        return {"configurable": configurable, "recursion_limit": 60}

    def _lock_for(self, thread_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._thread_locks.setdefault(thread_id, threading.Lock())

    def is_busy(self, thread_id: str) -> bool:
        return self._lock_for(thread_id).locked()

    def pending_approval(self, thread_id: str) -> Optional[int]:
        """Schedule id waiting for approval on this thread, if the graph is paused."""
        state = self.graph.get_state(self._config(thread_id))
        if state.next and "human_approval" in state.next:
            return state.values.get("proposed_schedule_id")
        return None

    def run(self, message: str, thread_id: str) -> AgentResponse:
        # A new message while a proposal is waiting simply starts a new turn; the
        # old proposal stays 'proposed' until it is superseded or decided.
        return self._execute({"messages": [HumanMessage(content=message)]}, thread_id)

    def resume(self, thread_id: str, approved: bool, feedback: str = "") -> AgentResponse:
        if self.pending_approval(thread_id) is None:
            raise NoPendingApprovalError(f"Thread '{thread_id}' has no schedule waiting for approval")
        return self._execute(Command(resume={"approved": approved, "feedback": feedback}), thread_id)

    def _execute(self, graph_input, thread_id: str) -> AgentResponse:
        lock = self._lock_for(thread_id)
        if not lock.acquire(blocking=False):
            raise ThreadBusyError(f"The agent is still working on an earlier request in thread '{thread_id}'")
        try:
            return self._execute_locked(graph_input, thread_id)
        finally:
            lock.release()

    def _execute_locked(self, graph_input, thread_id: str) -> AgentResponse:
        cfg = self._config(thread_id, deadline=time.monotonic() + self.turn_budget)
        trace: list[TraceStep] = []
        tool_calls: list[dict] = []
        for update in self.graph.stream(graph_input, cfg, stream_mode="updates"):
            for node, data in update.items():
                if node == "__interrupt__":
                    trace.append(TraceStep(node="human_approval",
                                           detail="Paused (interrupt): waiting for the student to approve or reject"))
                    continue
                trace.append(TraceStep(node=node, detail=_describe(node, data or {}, tool_calls)))

        state = self.graph.get_state(cfg)
        values = state.values
        awaiting = bool(state.next) and "human_approval" in state.next
        reply = ""
        for m in reversed(values.get("messages", [])):
            if isinstance(m, AIMessage) and not m.tool_calls and message_text(m).strip():
                reply = message_text(m)
                break
        schedule = None
        if values.get("proposed_schedule_id"):
            schedule = repository.get_schedule(values["proposed_schedule_id"])
        return AgentResponse(
            thread_id=thread_id, reply=reply,
            status="awaiting_approval" if awaiting else "completed",
            intent=values.get("intent"), proposed_schedule=schedule,
            trace=trace, tool_calls=tool_calls,
        )

    def list_threads(self, limit: int = 30) -> list[dict]:
        """Conversation threads stored by the checkpointer, most recently used first."""
        seen: dict[str, str] = {}
        for item in self.graph.checkpointer.list(None):
            tid = item.config["configurable"]["thread_id"]
            ts = item.checkpoint.get("ts", "")
            if tid not in seen or ts > seen[tid]:
                seen[tid] = ts
        threads = []
        for tid, ts in sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[:limit]:
            msgs = [m for m in self.history(tid) if m.role != "tool"]
            first_user = next((m.content for m in msgs if m.role == "user"), "")
            threads.append({"thread_id": tid, "updated_at": ts, "message_count": len(msgs),
                            "title": first_user[:80], "awaiting_approval": self.pending_approval(tid) is not None})
        return threads

    def history(self, thread_id: str) -> list[ChatMessage]:
        values = self.graph.get_state(self._config(thread_id)).values
        out = []
        for m in values.get("messages", []):
            if isinstance(m, HumanMessage):
                out.append(ChatMessage(role="user", content=message_text(m)))
            elif isinstance(m, AIMessage) and message_text(m).strip():
                out.append(ChatMessage(role="assistant", content=message_text(m)))
            elif isinstance(m, ToolMessage):
                out.append(ChatMessage(role="tool", content=message_text(m)[:2000], tool_name=m.name))
        return out


def _describe(node: str, data: dict, tool_calls: list) -> str:
    """Human-readable description of one node update (for the UI trace)."""
    if node == "understand":
        return f"Intent '{data.get('intent')}': {data.get('request_summary', '')}"
    if node == "retrieve":
        lines = (data.get("context") or "").count("\n- ")
        return f"Loaded tasks, preferences, current schedule and recent events from SQLite ({lines} task lines)"
    if node == "plan":
        msg = (data.get("messages") or [None])[-1]
        model = (getattr(msg, "response_metadata", None) or {}).get("model_name")
        via = f" [{model}]" if model else ""
        if isinstance(msg, AIMessage) and msg.tool_calls:
            for c in msg.tool_calls:
                tool_calls.append({"tool": c["name"], "args": c.get("args", {}), "status": "proposed"})
            return f"LLM{via} selected tool(s): " + ", ".join(c["name"] for c in msg.tool_calls)
        return f"LLM{via} wrote the response (no more tools needed)"
    if node == "execute_tools":
        parts = []
        for m in data.get("messages", []):
            ok = m.status != "error"
            for c in reversed(tool_calls):
                if c["tool"] == m.name and c["status"] == "proposed":
                    c["status"] = "success" if ok else "error"
                    c["result_preview"] = message_text(m)[:300]
                    break
            parts.append(f"{m.name} {'OK' if ok else 'ERROR'}")
        return "Executed: " + ", ".join(parts)
    if node == "review":
        if data.get("schedule_valid"):
            return "Schedule passed all validation checks"
        errs = data.get("validation_errors", [])
        return f"Schedule FAILED validation ({len(errs)} problem(s)) -> replanning: " + "; ".join(errs[:3])
    if node == "human_approval":
        return f"Student decision recorded: {data.get('approval') or 'rejected with feedback -> replanning'}"
    if node == "finalize":
        return "Final response prepared"
    return json.dumps(data, default=str)[:200]
