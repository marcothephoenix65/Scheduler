from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Job, JobStatus


def make_job(**overrides) -> Job:
    base_kwargs = dict(
        queue_name="default",
        job_type="email.send",
        payload_json={"to": "user@example.com"},
        status=JobStatus.AVAILABLE,
        priority=0,
        run_at=datetime.now(timezone.utc),
        attempt_count=0,
        max_attempts=3,
    )
    base_kwargs.update(overrides)
    return Job(**base_kwargs)


def assert_db_rejects_job(db_session, constraint_name: str, **overrides) -> None:
    db_session.add(make_job(**overrides))

    with pytest.raises(IntegrityError) as exc_info:
        db_session.flush()

    db_session.rollback()
    assert constraint_name in str(exc_info.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "lease_owner": None,
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        },
        {
            "lease_owner": "worker-1",
            "lease_expires_at": None,
        },
    ],
)
def test_db_rejects_leased_jobs_without_required_lease_fields(
    db_session, overrides
):
    assert_db_rejects_job(
        db_session,
        "ck_jobs_leased_requires_lease_fields",
        status=JobStatus.LEASED,
        **overrides,
    )


def test_db_rejects_negative_attempt_count(db_session):
    assert_db_rejects_job(
        db_session,
        "ck_jobs_attempt_count_non_negative",
        attempt_count=-1,
    )


def test_db_rejects_max_attempts_less_than_one(db_session):
    assert_db_rejects_job(
        db_session,
        "ck_jobs_max_attempts_at_least_one",
        max_attempts=0,
    )
