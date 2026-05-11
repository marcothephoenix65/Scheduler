from __future__ import annotations

import os

from hypothesis import settings as hypothesis_settings
import pytest

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://app:app@localhost:5433/scheduler_test"
)

# Set empty API keys so tests don't require auth headers
os.environ["API_KEY"] = ""
os.environ["ADMIN_API_KEY"] = ""

hypothesis_settings.register_profile(
    "deterministic",
    deadline=None,
    derandomize=True,
)
hypothesis_settings.load_profile("deterministic")

from app.db import SessionLocal, engine  # noqa: E402
from app.models import Job, JobExecutionHistory  # noqa: E402


@pytest.fixture()
def db_session():
    with engine.begin() as connection:
        connection.execute(JobExecutionHistory.__table__.delete())
        connection.execute(Job.__table__.delete())

    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        with engine.begin() as connection:
            connection.execute(JobExecutionHistory.__table__.delete())
            connection.execute(Job.__table__.delete())
