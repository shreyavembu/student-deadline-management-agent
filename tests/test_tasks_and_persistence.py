"""Scenarios 1, 2, 8 and 10: task CRUD, retrieval, deadline updates, persistence."""
import json
from datetime import datetime, timedelta

from backend import database, repository
from backend.agent.tools import add_task, get_student_tasks, update_task
from backend.models import Preferences, TaskCreate, TaskUpdate
from tests.conftest import add


def test_1_add_new_task(db):
    deadline = (datetime.now() + timedelta(days=5)).replace(microsecond=0)
    task = repository.create_task(TaskCreate(
        title="Compiler Design Assignment", description="LR parsing", task_type="Assignment",
        deadline=deadline, estimated_hours=5, importance="High", difficulty="Hard"))
    assert task.id is not None
    assert task.status == "pending"
    assert task.remaining_hours == 5  # defaults to the estimate
    assert task.deadline == deadline
    assert task.created_at is not None


def test_1b_add_task_through_agent_tool(db):
    result = json.loads(add_task.invoke({"title": "OS Assignment", "deadline": "2030-01-10",
                                         "estimated_hours": 2}))
    assert result["created"] is True
    stored = repository.get_task(result["task"]["id"])
    assert stored.deadline == datetime(2030, 1, 10, 23, 59)  # date only -> end of day


def test_2_retrieve_tasks_from_database(db):
    add("A", 3, 2)
    add("B", 1, 2)
    done = add("C", 2, 1)
    repository.update_task(done.id, TaskUpdate(status="completed"))

    assert [t.title for t in repository.list_tasks()] == ["B", "C", "A"]  # sorted by deadline
    assert [t.title for t in repository.list_tasks("pending")] == ["B", "A"]

    # The agent tool reads the same rows (no invented tasks).
    payload = json.loads(get_student_tasks.invoke({"status": "pending"}))
    assert payload["count"] == 2
    assert {t["title"] for t in payload["tasks"]} == {"A", "B"}


def test_8_update_changed_deadline(db):
    task = add("Presentation", 3, 4, task_type="Presentation")
    new_deadline = (datetime.now() + timedelta(days=7)).replace(hour=9, minute=0, second=0, microsecond=0)
    result = json.loads(update_task.invoke({"task_id": task.id,
                                            "deadline": new_deadline.strftime("%Y-%m-%dT%H:%M")}))
    assert result["updated"] is True
    assert any(c.startswith("deadline:") for c in result["changes"])
    assert repository.get_task(task.id).deadline == new_deadline
    # The change is remembered in the persistent planning log.
    assert any("deadline" in e.details for e in repository.recent_events())


def test_update_task_rejects_bad_input(db):
    task = add("X", 3, 2)
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        update_task.invoke({"task_id": task.id, "deadline": "next friday"})
    with pytest.raises(LookupError):
        update_task.invoke({"task_id": 9999, "remaining_hours": 1})


def test_10_tasks_and_preferences_persist_after_restart(tmp_path):
    path = tmp_path / "persist.db"
    database.set_db_path(path)
    database.init_db(seed=True)
    repository.save_preferences(Preferences(daily_study_hours=2.5, study_start_time="18:00",
                                            study_end_time="21:00", study_days=["Monday", "Friday"]))
    created = add("Persistent task", 4, 3)
    seeded_count = len(repository.list_tasks())

    # "Restart": forget the path, point at the same file again and re-run startup.
    database.set_db_path(tmp_path / "other.db")
    database.set_db_path(path)
    database.init_db(seed=True)

    tasks = repository.list_tasks()
    assert len(tasks) == seeded_count  # demo data is NOT inserted twice
    assert any(t.id == created.id and t.title == "Persistent task" for t in tasks)
    prefs = repository.get_preferences()
    assert prefs.daily_study_hours == 2.5
    assert prefs.study_days == ["Monday", "Friday"]
    assert prefs.study_start_time.strftime("%H:%M") == "18:00"


def test_delete_task_cascades_to_schedule_entries(db):
    from backend.scheduler import generate_schedule
    t = add("To delete", 3, 2)
    s = repository.save_schedule(generate_schedule(repository.list_tasks(), repository.get_preferences(),
                                                   datetime.now(), days=3))
    assert s.entries
    repository.delete_task(t.id)
    assert repository.get_schedule(s.id).entries == []
