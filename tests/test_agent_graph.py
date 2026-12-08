"""Scenarios 7 and 9 plus the LangGraph control flow (review, replan, approval,
iteration limit). The LLM is scripted (tests/fake_llm.py); everything else -
graph, tool execution, SQLite, scheduler and validator - is the real code."""
from collections import defaultdict

from langchain_core.messages import HumanMessage

from backend import repository
from backend.agent.service import StudyAgent, create_checkpointer
from backend.models import RequestAnalysis
from tests.fake_llm import answer, make_model, tool_call


def hours_by_task(schedule):
    out = defaultdict(float)
    for e in schedule.entries:
        out[e.task_id] += e.duration_minutes / 60
    return out


def intent(name, needs_schedule=False):
    return RequestAnalysis(intent=name, summary=f"test {name}", needs_schedule=needs_schedule)


def test_tool_selection_and_execution(demo_tasks, checkpointer):
    """The model proposes calculate_task_priority; the graph executes it against SQLite."""
    model = make_model([tool_call("calculate_task_priority"), answer("Do the ML assignment first.")],
                       [intent("prioritise")])
    agent = StudyAgent(model, checkpointer)
    res = agent.run("Which assignment is most urgent?", "t-prio")
    assert res.status == "completed"
    assert res.reply == "Do the ML assignment first."
    assert [c["tool"] for c in res.tool_calls] == ["calculate_task_priority"]
    assert res.tool_calls[0]["status"] == "success"
    assert '"ranking"' in res.tool_calls[0]["result_preview"]
    nodes = [s.node for s in res.trace]
    assert nodes == ["understand", "retrieve", "plan", "execute_tools", "plan", "finalize"]
    # The second LLM call received the tool result as a ToolMessage.
    second_prompt = model.calls[1]
    assert any(getattr(m, "type", "") == "tool" for m in second_prompt)


def test_schedule_generation_review_and_approval(demo_tasks, checkpointer):
    model = make_model([tool_call("create_study_schedule", {"days": 7}),
                        answer("Here is your plan.")], [intent("create_schedule", True)])
    agent = StudyAgent(model, checkpointer)
    res = agent.run("Create a study plan for this week", "t-plan")

    assert res.status == "awaiting_approval"            # paused by interrupt()
    assert res.proposed_schedule.validation_passed
    assert res.proposed_schedule.status == "proposed"
    assert "review" in [s.node for s in res.trace]
    assert agent.pending_approval("t-plan") == res.proposed_schedule.id

    done = agent.resume("t-plan", approved=True)        # Command(resume=...)
    assert done.status == "completed"
    assert repository.get_schedule(res.proposed_schedule.id).status == "approved"
    assert "approved" in done.reply
    assert agent.pending_approval("t-plan") is None


def test_7_reschedule_incomplete_task(demo_tasks, checkpointer):
    ml = demo_tasks["ml"]
    model = make_model([
        tool_call("create_study_schedule", {}), answer("Plan ready."),          # turn 1
        tool_call("get_current_schedule", {}, "c1"),                             # turn 2
        tool_call("update_task", {"task_id": ml.id, "remaining_hours": 3}, "c2"),
        tool_call("create_study_schedule", {}, "c3"),
        answer("I updated the ML assignment to 3 hours and rebuilt your plan."),
    ], [intent("create_schedule", True), intent("reschedule", True)])
    agent = StudyAgent(model, checkpointer)

    first = agent.run("Create a study plan", "t-resched")
    agent.resume("t-resched", approved=True)
    old = repository.get_schedule(first.proposed_schedule.id)

    res = agent.run("I couldn't finish my Machine Learning assignment today. I need another three hours.",
                    "t-resched")
    # Real database update happened through the tool.
    assert repository.get_task(ml.id).remaining_hours == 3
    assert [c["tool"] for c in res.tool_calls] == ["get_current_schedule", "update_task", "create_study_schedule"]
    assert all(c["status"] == "success" for c in res.tool_calls)
    new = res.proposed_schedule
    assert new.id != old.id and new.validation_passed
    assert hours_by_task(new)[ml.id] <= 3
    assert any("Machine Learning" in c for c in new.changes)   # explanation of what changed
    assert res.status == "awaiting_approval"
    agent.resume("t-resched", approved=True)
    assert repository.get_schedule(old.id).status == "superseded"
    assert repository.get_schedule(new.id).status == "approved"


def test_8b_deadline_change_through_agent(demo_tasks, checkpointer):
    pres = demo_tasks["pres"]
    new_deadline = pres.deadline.replace(hour=10, minute=0) + __import__("datetime").timedelta(days=4)
    model = make_model([
        tool_call("update_task", {"task_id": pres.id, "deadline": new_deadline.strftime("%Y-%m-%dT%H:%M")}),
        tool_call("create_study_schedule", {"days": 10}, "c2"),
        answer("Deadline moved; plan revised."),
    ], [intent("reschedule", True)])
    agent = StudyAgent(model, checkpointer)
    res = agent.run("My presentation deadline has moved to Monday.", "t-deadline")
    assert repository.get_task(pres.id).deadline == new_deadline
    assert res.proposed_schedule.validation_passed
    for e in res.proposed_schedule.entries:
        if e.task_id == pres.id:
            assert __import__("datetime").datetime.combine(e.date, e.end_time) <= new_deadline


def test_review_failure_triggers_replanning(demo_tasks, checkpointer):
    """The model first restricts the plan to one task; the validator rejects it
    because urgent work is unaccounted for, and the graph loops back to plan."""
    ml = demo_tasks["ml"]
    model = make_model([
        tool_call("create_study_schedule", {"task_ids": [ml.id]}),
        tool_call("create_study_schedule", {}, "c2"),
        answer("Revised plan includes all urgent tasks."),
    ], [intent("create_schedule", True)])
    agent = StudyAgent(model, checkpointer)
    res = agent.run("Plan my ML assignment", "t-replan")

    reviews = [s for s in res.trace if s.node == "review"]
    assert len(reviews) == 2
    assert "FAILED" in reviews[0].detail and "passed" in reviews[1].detail
    # The second planning call saw the validator's feedback.
    feedback_prompt = model.calls[1]
    assert "SCHEDULE REVIEW FEEDBACK" in feedback_prompt[0].content
    first_id = res.proposed_schedule.id - 1
    assert repository.get_schedule(first_id).status == "invalid"
    assert res.status == "awaiting_approval"


def test_replanning_stops_at_limit(demo_tasks, checkpointer):
    ml = demo_tasks["ml"]
    bad = [tool_call("create_study_schedule", {"task_ids": [ml.id]}, f"c{i}") for i in range(5)]
    model = make_model(bad, [intent("create_schedule", True)])
    agent = StudyAgent(model, checkpointer, max_replans=2)
    res = agent.run("Plan only ML", "t-limit")
    assert len([s for s in res.trace if s.node == "review"]) == 3   # 1 try + 2 replans
    assert res.status == "completed"
    assert "could not produce a schedule" in res.reply


def test_iteration_limit_prevents_infinite_tool_loop(demo_tasks, checkpointer):
    loop = [tool_call("get_student_tasks", {}, f"c{i}") for i in range(20)]
    agent = StudyAgent(make_model(loop, [intent("query_tasks")]), checkpointer, max_iterations=3)
    res = agent.run("What should I do?", "t-loop")
    assert len([s for s in res.trace if s.node == "execute_tools"]) == 2
    assert "step limit" in res.reply
    # Conversation remains usable afterwards (dangling tool calls were closed).
    agent2 = StudyAgent(make_model([answer("ok")], [intent("general")]), checkpointer)
    assert agent2.run("hello again", "t-loop").reply == "ok"


def test_invalid_tool_arguments_are_reported_to_model(demo_tasks, checkpointer):
    model = make_model([
        tool_call("update_task", {"task_id": demo_tasks["ml"].id, "deadline": "next friday"}),
        tool_call("update_task", {"task_id": 4242, "remaining_hours": 1}, "c2"),
        tool_call("no_such_tool", {}, "c3"),
        answer("Sorry, I need an exact date."),
    ], [intent("update_task")])
    res = StudyAgent(model, checkpointer).run("Move ML to next friday", "t-bad")
    assert [c["status"] for c in res.tool_calls] == ["error", "error", "error"]
    assert "invalid arguments" in res.tool_calls[0]["result_preview"]
    assert "does not exist" in res.tool_calls[1]["result_preview"]
    assert res.reply == "Sorry, I need an exact date."


def test_reject_with_feedback_replans(demo_tasks, checkpointer):
    model = make_model([
        tool_call("create_study_schedule", {"days": 7}), answer("Plan v1."),
        tool_call("create_study_schedule", {"days": 5}, "c2"), answer("Plan v2 over 5 days."),
    ], [intent("create_schedule", True)])
    agent = StudyAgent(model, checkpointer)
    first = agent.run("Plan my week", "t-reject")
    second = agent.resume("t-reject", approved=False, feedback="Only plan 5 days please")
    assert repository.get_schedule(first.proposed_schedule.id).status == "rejected"
    assert second.status == "awaiting_approval"
    assert second.proposed_schedule.id != first.proposed_schedule.id
    assert (second.proposed_schedule.end_date - second.proposed_schedule.start_date).days == 4


def test_9_separate_conversation_threads(demo_tasks, checkpointer):
    model = make_model([answer("Hi A"), answer("Hi B"), answer("A again")])
    agent = StudyAgent(model, checkpointer)
    agent.run("My name is Asha", "thread-A")
    agent.run("My name is Bala", "thread-B")
    agent.run("What is my name?", "thread-A")

    hist_a = [m.content for m in agent.history("thread-A")]
    hist_b = [m.content for m in agent.history("thread-B")]
    assert hist_a == ["My name is Asha", "Hi A", "What is my name?", "A again"]
    assert hist_b == ["My name is Bala", "Hi B"]
    # Conversation memory: the 3rd LLM call (thread A) saw thread A's earlier
    # messages and nothing from thread B.
    third_prompt = " ".join(str(m.content) for m in model.calls[2])
    assert "Asha" in third_prompt and "Bala" not in third_prompt


def test_10b_conversation_survives_restart(demo_tasks, tmp_path):
    path = tmp_path / "ckpt.db"
    StudyAgent(make_model([answer("Noted.")]), create_checkpointer(path)).run("Remember: I like mornings", "t-p")
    # New agent object + new checkpointer connection = simulated backend restart.
    restarted = StudyAgent(make_model([answer("ok")]), create_checkpointer(path))
    assert [m.content for m in restarted.history("t-p")][:2] == ["Remember: I like mornings", "Noted."]


def test_understand_falls_back_to_keywords_when_llm_fails(demo_tasks, checkpointer):
    model = make_model([answer("ok")])
    model.fail_structured = True
    res = StudyAgent(model, checkpointer).run("I couldn't finish my ML assignment", "t-fallback")
    assert res.intent == "reschedule"


def test_add_task_via_agent(demo_tasks, checkpointer):
    model = make_model([
        tool_call("add_task", {"title": "Cloud Computing Assignment", "deadline": "2030-03-04T23:59",
                               "task_type": "Assignment"}),
        answer("Added. I assumed 3 hours, Medium importance and Medium difficulty."),
    ], [intent("add_task")])
    StudyAgent(model, checkpointer).run("I have a new assignment due next Monday", "t-add")
    added = [t for t in repository.list_tasks() if t.title == "Cloud Computing Assignment"]
    assert len(added) == 1 and added[0].estimated_hours == 3


def test_human_message_is_stored_in_state(demo_tasks, checkpointer):
    agent = StudyAgent(make_model([answer("x")]), checkpointer)
    agent.run("hello", "t-state")
    values = agent.graph.get_state({"configurable": {"thread_id": "t-state"}}).values
    assert isinstance(values["messages"][0], HumanMessage)
    assert values["intent"] == "general" and values["iterations"] == 1


def _raise(exc):
    def step(_messages):
        raise exc
    return step


def test_fallback_model_used_when_main_model_fails(demo_tasks, checkpointer):
    """Main model hits a quota error; the fallback model answers (no crash)."""
    main = make_model([_raise(RuntimeError("429 RESOURCE_EXHAUSTED quota"))], [intent("query_tasks")])
    backup = make_model([answer("Answer from backup model.")])
    res = StudyAgent(main, checkpointer, fallback_llms=[backup]).run("What now?", "t-fallback-llm")
    assert res.reply == "Answer from backup model."


def test_all_models_failing_raises_clear_error(demo_tasks, checkpointer):
    import pytest
    from backend.agent.graph import LLMUnavailableError
    main = make_model([_raise(RuntimeError("429 RESOURCE_EXHAUSTED"))])
    backup = make_model([_raise(RuntimeError("503 UNAVAILABLE"))])
    with pytest.raises(LLMUnavailableError, match="429 quota exhausted.*503 overloaded"):
        StudyAgent(main, checkpointer, fallback_llms=[backup]).run("hi", "t-all-fail")
