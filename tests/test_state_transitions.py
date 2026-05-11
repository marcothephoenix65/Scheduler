from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from app.db import SessionLocal

from app.core.state import (
    InvalidTransition,
    LeaseError,
    determine_initial_status,
    transition_job_state,
)
from app.models import Job, JobExecutionHistory, JobStatus


FIXED_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def make_job(**overrides) -> Job:
    base_kwargs = dict(
        job_id=uuid.uuid4(),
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


def persist_job(db_session, **overrides) -> Job:
    job = make_job(**overrides)
    db_session.add(job)
    db_session.flush()
    db_session.commit()
    return job


def test_transition_to_leased_creates_execution_history(db_session):
    job = persist_job(db_session)
    lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-1",
        lease_expires_at=lease_expires_at,
    )

    db_session.refresh(updated)
    history_rows = db_session.query(
        JobExecutionHistory).filter_by(job_id=job.job_id).all()

    assert updated.status == JobStatus.LEASED
    assert updated.lease_owner == "worker-1"
    assert updated.lease_expires_at == lease_expires_at
    assert updated.attempt_count == 1
    assert len(history_rows) == 1
    assert history_rows[0].attempt_number == 1
    assert history_rows[0].worker_id == "worker-1"
    assert history_rows[0].lease_expired_at == lease_expires_at


def test_transition_to_leased_increments_attempt_count_each_time(db_session):
    job = persist_job(db_session)
    first_lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    first = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-1",
        lease_expires_at=first_lease_expires_at,
    )

    db_session.refresh(first)
    first.lease_owner = None
    first.lease_expires_at = None
    first.status = JobStatus.AVAILABLE
    db_session.add(first)
    db_session.commit()

    second_lease_expires_at = datetime.now(
        timezone.utc) + timedelta(minutes=10)
    second = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-2",
        lease_expires_at=second_lease_expires_at,
    )

    history_rows = (
        db_session.query(JobExecutionHistory)
        .filter_by(job_id=job.job_id)
        .order_by(JobExecutionHistory.attempt_number)
        .all()
    )

    assert second.attempt_count == 2
    assert len(history_rows) == 2
    assert [row.worker_id for row in history_rows] == ["worker-1", "worker-2"]
    assert [row.attempt_number for row in history_rows] == [1, 2]


def test_transition_to_leased_preserves_existing_job_payload(db_session):
    payload = {"to": "user@example.com", "template": "welcome"}
    job = persist_job(db_session, payload_json=payload)

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    assert updated.payload_json == payload


@pytest.mark.parametrize(
    "new_state,expected_state",
    [
        (JobStatus.SUCCEEDED, JobStatus.LEASED),
        (JobStatus.RETRY_WAIT, JobStatus.LEASED),
        (JobStatus.DEAD_LETTERED, JobStatus.LEASED),
    ],
)
def test_transition_from_leased_requires_current_lease_owner(
    db_session, new_state, expected_state
):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    with pytest.raises(LeaseError):
        transition_job_state(
            db_session,
            job.job_id,
            new_state,
            expected_state=expected_state,
            lease_owner="worker-2",
        )


@pytest.mark.parametrize(
    "new_state,expected_owner,expected_error_code,expected_dlq_reason",
    [
        (JobStatus.SUCCEEDED, None, None, None),
        (JobStatus.RETRY_WAIT, None, "TRANSIENT", None),
        (JobStatus.DEAD_LETTERED, None, None, "exhausted retries"),
    ],
)
def test_terminal_transitions_clear_lease_fields_and_set_terminal_metadata(
    db_session,
    new_state,
    expected_owner,
    expected_error_code,
    expected_dlq_reason,
):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    updated = transition_job_state(
        db_session,
        job.job_id,
        new_state,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
        error_code=expected_error_code or "TRANSIENT",
        error_message="temporary failure",
        dlq_reason=expected_dlq_reason,
    )

    assert updated.status == new_state
    assert updated.lease_owner == expected_owner
    assert updated.lease_expires_at is None
    if new_state == JobStatus.SUCCEEDED:
        assert updated.completed_at is not None
        assert updated.last_error_code is None
        assert updated.dlq_reason is None
    elif new_state == JobStatus.RETRY_WAIT:
        assert updated.last_error_code == "TRANSIENT"
        assert updated.last_error_message == "temporary failure"
        assert updated.completed_at is None
    elif new_state == JobStatus.DEAD_LETTERED:
        assert updated.dlq_reason == "exhausted retries"
        assert updated.completed_at is not None


def test_transition_to_succeeded_clears_lease_and_sets_completed_at(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.SUCCEEDED,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
    )

    assert updated.status == JobStatus.SUCCEEDED
    assert updated.lease_owner is None
    assert updated.lease_expires_at is None
    assert updated.completed_at is not None


def test_transition_to_retry_wait_records_error_fields(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.RETRY_WAIT,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
        error_code="TRANSIENT",
        error_message="temporary failure",
    )

    assert updated.status == JobStatus.RETRY_WAIT
    assert updated.lease_owner is None
    assert updated.lease_expires_at is None
    assert updated.last_error_code == "TRANSIENT"
    assert updated.last_error_message == "temporary failure"


def test_transition_job_state_can_defer_commit_for_callers(db_session):
    job = persist_job(db_session)

    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    with SessionLocal() as other_session:
        fresh_job = other_session.get(Job, job.job_id)

    assert fresh_job is not None
    assert fresh_job.status == JobStatus.AVAILABLE
    assert fresh_job.attempt_count == 0

    db_session.commit()

    with SessionLocal() as other_session:
        committed_job = other_session.get(Job, job.job_id)

    assert committed_job is not None
    assert committed_job.status == JobStatus.LEASED
    assert committed_job.attempt_count == 1


class TestDetermineInitialStatus:
    """Test initial job status determination based on run_at."""

    def test_run_at_in_past_returns_available(self):
        """Job scheduled in the past should start AVAILABLE."""
        past = FIXED_NOW - timedelta(hours=1)
        status = determine_initial_status(past, now=FIXED_NOW)
        assert status == JobStatus.AVAILABLE

    def test_run_at_now_returns_available(self):
        """Job scheduled for now should start AVAILABLE."""
        status = determine_initial_status(FIXED_NOW, now=FIXED_NOW)
        assert status == JobStatus.AVAILABLE

    def test_run_at_in_future_returns_pending(self):
        """Job scheduled in the future should start PENDING."""
        future = FIXED_NOW + timedelta(hours=1)
        status = determine_initial_status(future, now=FIXED_NOW)
        assert status == JobStatus.PENDING

    def test_run_at_just_past_now_returns_available(self):
        """Job with run_at just past now should still be AVAILABLE."""
        just_past = FIXED_NOW - timedelta(milliseconds=1)
        status = determine_initial_status(just_past, now=FIXED_NOW)
        assert status == JobStatus.AVAILABLE

    def test_run_at_just_future_now_returns_pending(self):
        """Job with run_at just in future should be PENDING."""
        just_future = FIXED_NOW + timedelta(milliseconds=1)
        status = determine_initial_status(just_future, now=FIXED_NOW)
        assert status == JobStatus.PENDING


def test_transition_to_dead_lettered_sets_reason_and_completed_at(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=2,
    )

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.DEAD_LETTERED,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
        dlq_reason="exhausted retries",
    )

    assert updated.status == JobStatus.DEAD_LETTERED
    assert updated.lease_owner is None
    assert updated.lease_expires_at is None
    assert updated.dlq_reason == "exhausted retries"
    assert updated.completed_at is not None


def test_transition_rejects_wrong_expected_state(db_session):
    job = persist_job(db_session, status=JobStatus.AVAILABLE)

    with pytest.raises(InvalidTransition):
        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )


def test_transition_rejects_unknown_job_id(db_session):
    with pytest.raises(ValueError):
        transition_job_state(
            db_session,
            uuid.uuid4(),
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-1",
        )


def test_transition_rejects_non_uuid_job_id(db_session):
    with pytest.raises(TypeError):
        transition_job_state(
            db_session,
            "not-a-uuid",  # type: ignore[arg-type]
            JobStatus.SUCCEEDED,
        )


def test_transition_rejects_wrong_lease_owner(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    with pytest.raises(LeaseError):
        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",
        )


def test_transition_requires_lease_details_for_leased_state(db_session):
    job = persist_job(db_session)

    with pytest.raises(ValueError):
        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner=None,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

    with pytest.raises(ValueError):
        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=None,
        )


def test_transition_rejects_lease_with_missing_expected_state_when_current_is_not_available(
    db_session,
):
    job = persist_job(
        db_session,
        status=JobStatus.RETRY_WAIT,
        lease_owner=None,
        lease_expires_at=None,
        attempt_count=1,
    )

    with pytest.raises(InvalidTransition):
        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )


def test_transition_to_succeeded_does_not_create_execution_history(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.SUCCEEDED,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
    )

    history_rows = db_session.query(
        JobExecutionHistory).filter_by(job_id=job.job_id).all()

    assert len(history_rows) == 0


def test_transition_to_retry_wait_does_not_create_execution_history(db_session):
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.RETRY_WAIT,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
        error_code="TRANSIENT",
        error_message="temporary failure",
    )

    history_rows = db_session.query(
        JobExecutionHistory).filter_by(job_id=job.job_id).all()

    assert len(history_rows) == 0


def test_transition_from_leased_to_pending_clears_lease_fields(db_session):
    """Test the catch-all else clause for unhandled terminal transitions."""
    job = persist_job(
        db_session,
        status=JobStatus.LEASED,
        lease_owner="worker-1",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        attempt_count=1,
    )

    updated = transition_job_state(
        db_session,
        job.job_id,
        JobStatus.PENDING,
        expected_state=JobStatus.LEASED,
        lease_owner="worker-1",
    )

    assert updated.status == JobStatus.PENDING
    assert updated.lease_owner is None
    assert updated.lease_expires_at is None
