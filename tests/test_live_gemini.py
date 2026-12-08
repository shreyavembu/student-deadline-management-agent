"""Live Gemini integration test - runs ONLY when GOOGLE_API_KEY is configured.

Run explicitly with:  pytest tests/test_live_gemini.py -v
"""
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend import config, repository
from backend.agent.service import StudyAgent

pytestmark = pytest.mark.skipif(not config.llm_configured(), reason="GOOGLE_API_KEY not set")


def test_live_gemini_selects_tools_and_builds_schedule(demo_tasks):
    from backend.agent.llm import create_fallback_llms, create_gemini_llm

    agent = StudyAgent(create_gemini_llm(), InMemorySaver(), fallback_llms=create_fallback_llms())
    res = agent.run("Create a study plan for the next 5 days.", "live-test")
    tools = [c["tool"] for c in res.tool_calls]
    assert "create_study_schedule" in tools, f"model called {tools}"
    assert res.proposed_schedule is not None and res.proposed_schedule.validation_passed
    assert res.status == "awaiting_approval"
    done = agent.resume("live-test", approved=True)
    assert repository.get_schedule(res.proposed_schedule.id).status == "approved"
    assert done.status == "completed"
