from __future__ import annotations

import os

import pytest

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://app:app@localhost:5433/scheduler_test"
)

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
