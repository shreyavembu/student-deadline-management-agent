"""A scripted chat model for deterministic tests (NOT Gemini).

It returns pre-written AIMessages in order, so a test can say "the model
decides to call update_task, then create_study_schedule, then answers". The
graph, the tool execution, the database and the validator are all real; only
the LLM's decisions are scripted.
"""
from __future__ import annotations

from typing import Any, Callable, Optional, Union

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda

from backend.models import RequestAnalysis

Step = Union[AIMessage, Callable[[list], AIMessage]]


class ScriptedChatModel(BaseChatModel):
    steps: list = []               # AIMessages (or callables building one from the prompt)
    intents: list = []             # RequestAnalysis objects for the understand node
    calls: list = []               # prompts received (for assertions)
    fail_structured: bool = False  # simulate a failing classification call

    @property
    def _llm_type(self) -> str:
        return "scripted-test-model"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(messages)
        if not self.steps:
            msg = AIMessage(content="(script finished)")
        else:
            step = self.steps.pop(0)
            msg = step(messages) if callable(step) else step
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools, **kwargs):
        return self  # tools are executed by the graph, not by the model

    def with_structured_output(self, schema, **kwargs):
        def classify(_prompt):
            if self.fail_structured:
                raise RuntimeError("simulated classifier failure")
            if self.intents:
                return self.intents.pop(0)
            return RequestAnalysis(intent="general", summary="test", needs_schedule=False)
        return RunnableLambda(classify)


def tool_call(name: str, args: Optional[dict] = None, call_id: Optional[str] = None) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": call_id or f"call_{name}"}])


def answer(text: str) -> AIMessage:
    return AIMessage(content=text)


def make_model(steps: list[Any], intents: Optional[list] = None) -> ScriptedChatModel:
    return ScriptedChatModel(steps=list(steps), intents=list(intents or []), calls=[])
