"""Shared pytest fixtures: every test gets its own temporary SQLite database."""
from datetime import datetime, timedelta

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend import database, repository
from backend.models import Preferences, TaskCreate


@pytest.fixture()
def db(tmp_path):
    database.set_db_path(tmp_path / "test.db")
    database.init_db(seed=False)
    # Wide study window so tests do not depend on the time of day they run.
    repository.save_preferences(Preferences(
        daily_study_hours=4, study_start_time="00:00", study_end_time="23:59",
        session_minutes=60, break_minutes=10,
    ))
    yield tmp_path / "test.db"


def add(title, days, hours, importance="Medium", difficulty="Medium", task_type="Assignment"):
    return repository.create_task(TaskCreate(
        title=title, task_type=task_type,
        deadline=(datetime.now() + timedelta(days=days)).replace(second=0, microsecond=0),
        estimated_hours=hours, importance=importance, difficulty=difficulty,
    ))


@pytest.fixture()
def demo_tasks(db):
    """The three-task scenario from the project brief."""
    ml = add("Machine Learning Assignment", 2, 6, "High", "Hard")
    pres = add("Data Visualisation Presentation", 3, 4, "Medium", "Medium", "Presentation")
    stats = add("Statistics Examination", 4, 8, "High", "Medium", "Examination")
    return {"ml": ml, "pres": pres, "stats": stats}


@pytest.fixture()
def checkpointer():
    return InMemorySaver()
