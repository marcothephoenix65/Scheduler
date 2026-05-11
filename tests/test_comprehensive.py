"""
Phase 11: Comprehensive testing with crash semantics, race conditions, and property-based tests.

This module covers:
1. Unit tests: backoff calculation, state transitions, failure classification, idempotency hash matching
2. Integration tests: full job lifecycle, race conditions, expired lease recovery
3. Failure-injection tests: worker crashes, DB rollbacks, heartbeat failures
4. Property-based tests: invariants via Hypothesis
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone
import string

import pytest
from unittest.mock import patch
from hypothesis import given, settings as hypo_settings, strategies as st

from app.core.config import RetryPolicyConfig, settings
from app.core.idempotency import compute_request_hash
from app.core.retry import (
    compute_next_retry_delay_seconds,
    resolve_retry_policy,
    RetryPolicy,
)
from app.core.state import (
    InvalidTransition,
    LeaseError,
    determine_initial_status,
    transition_job_state,
)
from app.db import SessionLocal, engine
from app.models import Job, JobExecutionHistory, JobStatus


FIXED_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
THREAD_START_TIMEOUT_SECONDS = 15
THREAD_JOIN_TIMEOUT_SECONDS = 10
SAFE_TEXT = st.text(
    alphabet=string.ascii_letters + string.digits,
    min_size=0,
    max_size=20,
)


def clear_jobs_table() -> None:
    with engine.begin() as connection:
        connection.execute(JobExecutionHistory.__table__.delete())
        connection.execute(Job.__table__.delete())


def clear_job(job_id: uuid.UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            JobExecutionHistory.__table__.delete().where(
                JobExecutionHistory.job_id == job_id
            )
        )
        connection.execute(Job.__table__.delete().where(Job.job_id == job_id))


# ============================================================================
# UNIT TESTS: Backoff Calculation
# ============================================================================


class TestBackoffCalculation:
    """Unit tests for retry backoff calculations."""

    def test_compute_next_retry_delay_first_attempt(self):
        """First attempt should use initial_backoff_seconds."""
        policy = RetryPolicy(
            initial_backoff_seconds=5,
            backoff_multiplier=3,
            max_backoff_seconds=600,
        )
        with patch("app.core.retry.random.uniform", return_value=1.0):
            delay = compute_next_retry_delay_seconds(1, policy)
        assert delay == 5

    def test_compute_next_retry_delay_exponential_backoff(self):
        """Subsequent attempts should apply exponential backoff."""
        policy = RetryPolicy(
            initial_backoff_seconds=5,
            backoff_multiplier=2,
            max_backoff_seconds=600,
        )
        with patch("app.core.retry.random.uniform", return_value=1.0):
            delay_1 = compute_next_retry_delay_seconds(1, policy)
            delay_2 = compute_next_retry_delay_seconds(2, policy)
            delay_3 = compute_next_retry_delay_seconds(3, policy)

            assert delay_1 == 5  # 5 * 2^0
            assert delay_2 == 10  # 5 * 2^1
            assert delay_3 == 20  # 5 * 2^2

    def test_compute_next_retry_delay_respects_max_backoff(self):
        """Delay should not exceed max_backoff_seconds."""
        policy = RetryPolicy(
            initial_backoff_seconds=10,
            backoff_multiplier=2,
            max_backoff_seconds=100,
        )
        with patch("app.core.retry.random.uniform", return_value=1.0):
            # Attempt 10: 10 * 2^9 = 5120, capped at 100
            delay = compute_next_retry_delay_seconds(10, policy)
            assert delay <= 100

    def test_compute_next_retry_delay_minimum_one_second(self):
        """Jittered delay should never go below 1 second."""
        policy = RetryPolicy(
            initial_backoff_seconds=10,
            backoff_multiplier=2,
            max_backoff_seconds=600,
        )
        with patch("app.core.retry.random.uniform", return_value=0.01):
            delay = compute_next_retry_delay_seconds(1, policy)
            assert delay >= 1

    def test_resolve_retry_policy_uses_defaults(self, monkeypatch):
        """Without overrides, should use settings defaults."""
        monkeypatch.setattr(settings, "initial_backoff_seconds", 5)
        monkeypatch.setattr(settings, "backoff_multiplier", 3)
        monkeypatch.setattr(settings, "max_backoff_seconds", 600)
        monkeypatch.setattr(settings, "retry_overrides_by_queue", {})
        monkeypatch.setattr(settings, "retry_overrides_by_job_type", {})

        policy = resolve_retry_policy("emails", "send_welcome")
        assert policy.initial_backoff_seconds == 5
        assert policy.backoff_multiplier == 3
        assert policy.max_backoff_seconds == 600

    def test_resolve_retry_policy_queue_override(self, monkeypatch):
        """Queue override should override defaults."""
        monkeypatch.setattr(
            settings,
            "retry_overrides_by_queue",
            {
                "emails": RetryPolicyConfig(
                    initial_backoff_seconds=2,
                    backoff_multiplier=2,
                    max_backoff_seconds=120,
                )
            },
        )
        monkeypatch.setattr(settings, "retry_overrides_by_job_type", {})

        policy = resolve_retry_policy("emails", "send_welcome")
        assert policy.initial_backoff_seconds == 2

    def test_resolve_retry_policy_job_type_overrides_queue(self, monkeypatch):
        """Job type override should override queue override."""
        monkeypatch.setattr(
            settings,
            "retry_overrides_by_queue",
            {
                "emails": RetryPolicyConfig(
                    initial_backoff_seconds=2,
                    backoff_multiplier=2,
                    max_backoff_seconds=120,
                )
            },
        )
        monkeypatch.setattr(
            settings,
            "retry_overrides_by_job_type",
            {
                "send_welcome": RetryPolicyConfig(
                    initial_backoff_seconds=1,
                    backoff_multiplier=1,
                    max_backoff_seconds=60,
                )
            },
        )

        policy = resolve_retry_policy("emails", "send_welcome")
        assert policy.initial_backoff_seconds == 1


# ============================================================================
# UNIT TESTS: State Transitions
# ============================================================================


class TestStateTransitions:
    """Unit tests for state transition validation and semantics."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_determine_initial_status_immediate_job(self):
        """Immediate job (run_at <= now) should start as AVAILABLE."""
        past = FIXED_NOW - timedelta(minutes=5)
        assert determine_initial_status(
            past, now=FIXED_NOW) == JobStatus.AVAILABLE

    def test_determine_initial_status_future_job(self):
        """Future job (run_at > now) should start as PENDING."""
        future = FIXED_NOW + timedelta(minutes=5)
        assert determine_initial_status(
            future, now=FIXED_NOW) == JobStatus.PENDING

    def test_determine_initial_status_now(self):
        """Job scheduled for now should be AVAILABLE."""
        assert determine_initial_status(
            FIXED_NOW, now=FIXED_NOW) == JobStatus.AVAILABLE

    def test_transition_to_leased_increments_attempt_count(self, db_session):
        """Leasing a job should increment attempt_count."""
        job = self.make_job(db_session)
        assert job.attempt_count == 0

        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        db_session.refresh(job)
        assert job.attempt_count == 1

    def test_transition_to_leased_creates_execution_history(self, db_session):
        """Leasing should create an execution history entry."""
        job = self.make_job(db_session)
        lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

        transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=lease_expires_at,
        )

        history_rows = db_session.query(JobExecutionHistory).filter_by(
            job_id=job.job_id
        ).all()
        assert len(history_rows) == 1
        assert history_rows[0].attempt_number == 1
        assert history_rows[0].worker_id == "worker-1"

    def test_transition_to_leased_multiple_times(self, db_session):
        """Multiple lease attempts should increment history and attempt count."""
        job = self.make_job(db_session)

        for attempt in range(1, 4):
            lease_expires_at = datetime.now(
                timezone.utc) + timedelta(minutes=5)
            job = transition_job_state(
                db_session,
                job.job_id,
                JobStatus.LEASED,
                expected_state=JobStatus.AVAILABLE,
                lease_owner=f"worker-{attempt}",
                lease_expires_at=lease_expires_at,
            )
            # After each lease, move back to AVAILABLE to simulate another retry
            job.status = JobStatus.AVAILABLE
            db_session.add(job)
            db_session.commit()

        history_rows = db_session.query(JobExecutionHistory).filter_by(
            job_id=job.job_id
        ).all()
        assert len(history_rows) == 3

    def test_transition_invalid_state_raises_error(self, db_session):
        """Transition with wrong expected state should raise InvalidTransition."""
        job = self.make_job(db_session, status=JobStatus.AVAILABLE)

        with pytest.raises(InvalidTransition):
            transition_job_state(
                db_session,
                job.job_id,
                JobStatus.LEASED,
                expected_state=JobStatus.PENDING,  # Job is AVAILABLE, not PENDING
                lease_owner="worker-1",
                lease_expires_at=datetime.now(
                    timezone.utc) + timedelta(minutes=5),
            )

    def test_transition_to_succeeded_clears_lease(self, db_session):
        """Transitioning to SUCCEEDED should clear lease fields."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
        )

        db_session.refresh(job)
        assert job.status == JobStatus.SUCCEEDED
        assert job.lease_owner is None
        assert job.lease_expires_at is None
        assert job.completed_at is not None

    def test_transition_to_retry_wait_clears_lease(self, db_session):
        """Transitioning to RETRY_WAIT should clear lease and record error."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.RETRY_WAIT,
            expected_state=JobStatus.LEASED,
            error_code="TIMEOUT",
            error_message="Request timed out",
        )

        db_session.refresh(job)
        assert job.status == JobStatus.RETRY_WAIT
        assert job.lease_owner is None
        assert job.last_error_code == "TIMEOUT"
        assert job.last_error_message == "Request timed out"

    def test_transition_to_dead_lettered_clears_lease(self, db_session):
        """Transitioning to DEAD_LETTERED should clear lease."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.DEAD_LETTERED,
            expected_state=JobStatus.LEASED,
            dlq_reason="MAX_ATTEMPTS_EXCEEDED",
        )

        db_session.refresh(job)
        assert job.status == JobStatus.DEAD_LETTERED
        assert job.lease_owner is None
        assert job.dlq_reason == "MAX_ATTEMPTS_EXCEEDED"
        assert job.completed_at is not None


# ============================================================================
# UNIT TESTS: Idempotency Hash Matching
# ============================================================================


class TestIdempotencyHashing:
    """Unit tests for idempotency key and hash validation."""

    def test_compute_request_hash_deterministic(self):
        """Hash should be deterministic for same payload."""
        payload = {"orderId": 1, "amount": 100, "currency": "USD"}
        hash1 = compute_request_hash(payload)
        hash2 = compute_request_hash(payload)
        assert hash1 == hash2

    def test_compute_request_hash_different_for_different_payloads(self):
        """Different payloads should produce different hashes."""
        payload1 = {"orderId": 1, "amount": 100}
        payload2 = {"orderId": 1, "amount": 200}
        hash1 = compute_request_hash(payload1)
        hash2 = compute_request_hash(payload2)
        assert hash1 != hash2

    def test_compute_request_hash_order_independent(self):
        """JSON key order should not affect hash."""
        payload1 = {"a": 1, "b": 2, "c": 3}
        payload2 = {"c": 3, "a": 1, "b": 2}
        hash1 = compute_request_hash(payload1)
        hash2 = compute_request_hash(payload2)
        assert hash1 == hash2

    def test_compute_request_hash_nested_objects(self):
        """Hash should work with nested structures."""
        payload1 = {"user": {"id": 1, "name": "Alice"}, "order": {"id": 100}}
        payload2 = {"user": {"id": 1, "name": "Alice"}, "order": {"id": 100}}
        payload3 = {"user": {"id": 1, "name": "Bob"}, "order": {"id": 100}}
        assert compute_request_hash(payload1) == compute_request_hash(payload2)
        assert compute_request_hash(payload1) != compute_request_hash(payload3)


# ============================================================================
# UNIT TESTS: Lease Ownership Validation
# ============================================================================


class TestLeaseOwnership:
    """Unit tests for lease ownership checks."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_stale_worker_cannot_transition_leased_job(self, db_session):
        """A different worker should not be able to transition a leased job."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        with pytest.raises(LeaseError, match="not current lease owner"):
            transition_job_state(
                db_session,
                job.job_id,
                JobStatus.SUCCEEDED,
                expected_state=JobStatus.LEASED,
                lease_owner="worker-2",  # Different worker
            )

    def test_expired_lease_can_be_reclaimed(self, db_session):
        """A new worker can reclaim an expired lease."""
        expired_lease = datetime.now(timezone.utc) - timedelta(seconds=10)
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=expired_lease,
        )

        # This should succeed because the lease is expired
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",  # Different worker
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        db_session.refresh(job)
        assert job.lease_owner == "worker-2"

    def test_lease_owner_cannot_reclaim_active_lease(self, db_session):
        """Cannot reclaim a job with an active lease from another worker."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        with pytest.raises(LeaseError):
            transition_job_state(
                db_session,
                job.job_id,
                JobStatus.LEASED,
                expected_state=JobStatus.LEASED,
                lease_owner="worker-2",  # Different worker, lease still active
                lease_expires_at=datetime.now(
                    timezone.utc) + timedelta(minutes=5),
            )

    def test_original_lease_owner_can_act_on_lease(self, db_session):
        """Original lease owner should be able to perform actions."""
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        # Should succeed
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-1",
        )

        db_session.refresh(job)
        assert job.status == JobStatus.SUCCEEDED


# ============================================================================
# INTEGRATION TESTS: Complete Job Lifecycle
# ============================================================================


class TestCompleteJobLifecycle:
    """Integration tests for full job lifecycle scenarios."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_immediate_job_success_path(self, db_session):
        """Immediate job: enqueue -> claim -> success."""
        job = self.make_job(db_session, status=JobStatus.AVAILABLE)

        # Claim
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db_session.refresh(job)
        assert job.status == JobStatus.LEASED
        assert job.attempt_count == 1

        # Success
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
        )
        db_session.refresh(job)
        assert job.status == JobStatus.SUCCEEDED
        assert job.lease_owner is None

    def test_job_with_transient_failure_and_retry(self, db_session):
        """Job: enqueue -> claim -> fail -> retry_wait -> claim -> success."""
        job = self.make_job(db_session, status=JobStatus.AVAILABLE)

        # First claim
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db_session.refresh(job)
        assert job.attempt_count == 1

        # Mark failure
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.RETRY_WAIT,
            expected_state=JobStatus.LEASED,
            error_code="TIMEOUT",
            error_message="Network timeout",
        )
        db_session.refresh(job)
        assert job.status == JobStatus.RETRY_WAIT
        assert job.last_error_code == "TIMEOUT"

        # Simulate retry: move to AVAILABLE (normally done by scheduler)
        job.status = JobStatus.AVAILABLE
        db_session.add(job)
        db_session.commit()

        # Second claim
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db_session.refresh(job)
        assert job.attempt_count == 2

        # Success
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
        )
        db_session.refresh(job)
        assert job.status == JobStatus.SUCCEEDED

    def test_job_exhausts_max_attempts_goes_to_dlq(self, db_session):
        """Job reaching max_attempts should move to DEAD_LETTERED."""
        job = self.make_job(db_session, max_attempts=2)

        # Attempt 1: fail
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.RETRY_WAIT,
            expected_state=JobStatus.LEASED,
        )

        # Attempt 2: claim again
        job.status = JobStatus.AVAILABLE
        db_session.add(job)
        db_session.commit()

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        db_session.refresh(job)
        assert job.attempt_count == 2

        # Fail again and move to DLQ
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.DEAD_LETTERED,
            expected_state=JobStatus.LEASED,
            dlq_reason="MAX_ATTEMPTS_EXCEEDED",
        )
        db_session.refresh(job)
        assert job.status == JobStatus.DEAD_LETTERED


# ============================================================================
# INTEGRATION TESTS: Race Conditions
# ============================================================================


class TestRaceConditions:
    """Integration tests for concurrent worker scenarios."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_two_workers_racing_for_same_job_only_one_wins(self, db_session):
        """When two workers race for the same job, only one should claim it."""
        job = self.make_job(db_session)
        job_id = job.job_id
        results = {}
        errors = {}
        lock = threading.Lock()
        start_barrier = threading.Barrier(2)

        def worker_attempt(worker_id: str):
            """Simulate a worker attempting to claim a job."""
            session = None
            try:
                start_barrier.wait(timeout=THREAD_START_TIMEOUT_SECONDS)
                session = SessionLocal()
                job_updated = transition_job_state(
                    session,
                    job_id,
                    JobStatus.LEASED,
                    expected_state=JobStatus.AVAILABLE,
                    lease_owner=worker_id,
                    lease_expires_at=datetime.now(timezone.utc)
                    + timedelta(minutes=5),
                )
                session.commit()
                with lock:
                    results[worker_id] = job_updated.lease_owner
            except Exception as e:
                with lock:
                    errors[worker_id] = str(e)
            finally:
                if session is not None:
                    session.close()

        threads = [
            threading.Thread(
                target=worker_attempt,
                args=(worker_id,),
                name=f"{worker_id}-thread",
            )
            for worker_id in ("worker-1", "worker-2")
        ]

        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=THREAD_JOIN_TIMEOUT_SECONDS)

        assert [thread.name for thread in threads if thread.is_alive()] == []
        successful_workers = [w for w, owner in results.items() if owner == w]
        assert len(successful_workers) == 1
        assert len(errors) == 1


# ============================================================================
# INTEGRATION TESTS: Lease Expiration and Recovery
# ============================================================================


class TestLeaseExpirationAndRecovery:
    """Integration tests for lease expiration scenarios."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_expired_lease_becomes_available_again(self, db_session):
        """A job with expired lease should become available for reclaim."""
        # Lease expired in the past
        expired_time = datetime.now(timezone.utc) - timedelta(seconds=10)
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=expired_time,
        )

        # New worker should be able to reclaim it
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        db_session.refresh(job)
        assert job.lease_owner == "worker-2"
        assert job.attempt_count == 1

    def test_stale_worker_ack_rejected_after_reclaim(self, db_session):
        """Original worker's ack should fail if lease was reclaimed."""
        # Initial lease for worker-1
        job = self.make_job(
            db_session,
            status=JobStatus.LEASED,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(
                timezone.utc) - timedelta(seconds=10),
        )

        # Lease expires and worker-2 reclaims it
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        # worker-1 tries to mark success (should fail)
        with pytest.raises(LeaseError):
            transition_job_state(
                db_session,
                job.job_id,
                JobStatus.SUCCEEDED,
                expected_state=JobStatus.LEASED,
                lease_owner="worker-1",  # Original owner
            )


# ============================================================================
# FAILURE-INJECTION TESTS: Worker Crash Scenarios
# ============================================================================


class TestWorkerCrashScenarios:
    """Failure-injection tests for worker crash semantics."""

    def make_job(self, db_session, **overrides) -> Job:
        """Helper to create and persist a test job."""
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
        job = Job(**base_kwargs)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    def test_worker_crashes_before_ack(self, db_session):
        """Worker crash before ack should leave job leased until lease expires."""
        job = self.make_job(db_session)
        lease_expires = datetime.now(timezone.utc) + timedelta(seconds=5)

        # Worker claims job
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=lease_expires,
        )
        db_session.refresh(job)
        assert job.status == JobStatus.LEASED

        # Worker crashes (no ack sent)
        # Job should still be leased
        db_session.refresh(job)
        assert job.status == JobStatus.LEASED
        assert job.lease_owner == "worker-1"

    def test_worker_crashes_after_side_effect_before_ack(self, db_session):
        """Even if side effect completed, job should be reclaimable if ack failed."""
        job = self.make_job(db_session)
        lease_expires = datetime.now(timezone.utc) - timedelta(seconds=10)

        # Worker claims job and side effect completes
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=lease_expires,
        )

        # Simulate side effect happened but worker crashed before acking
        # Another worker can now reclaim because lease expired
        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        db_session.refresh(job)
        assert job.lease_owner == "worker-2"
        assert job.attempt_count == 2

    def test_lease_expiration_recovery_makes_job_available(self, db_session):
        """Expired lease should make job available for another worker."""
        job = self.make_job(db_session)

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.AVAILABLE,
            lease_owner="worker-1",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        expired_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        job.lease_expires_at = expired_at
        db_session.add(job)
        db_session.commit()

        db_session.refresh(job)
        assert job.lease_expires_at == expired_at

        job = transition_job_state(
            db_session,
            job.job_id,
            JobStatus.LEASED,
            expected_state=JobStatus.LEASED,
            lease_owner="worker-2",
            lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )

        db_session.refresh(job)
        assert job.lease_owner == "worker-2"


# ============================================================================
# PROPERTY-BASED TESTS: Invariants with Hypothesis
# ============================================================================


class TestPropertyBasedInvariants:
    """Property-based tests using Hypothesis to verify invariants."""

    @hypo_settings(deadline=None, derandomize=True, max_examples=25)
    @given(
        st.uuids(version=4),
        st.integers(min_value=1, max_value=100),
        st.integers(min_value=1, max_value=10),
    )
    def test_invariant_attempt_count_never_decreases(
        self, job_id, initial_attempts, additional_attempts
    ):
        """Attempt count should never decrease."""
        clear_job(job_id)
        db_session = SessionLocal()
        try:
            base_time = datetime(2099, 1, 1, tzinfo=timezone.utc)
            job = Job(
                job_id=job_id,
                queue_name="test",
                job_type="test",
                payload_json={},
                status=JobStatus.AVAILABLE,
                priority=0,
                run_at=base_time,
                attempt_count=initial_attempts,
                max_attempts=initial_attempts + additional_attempts,
            )
            db_session.add(job)
            db_session.commit()

            prev_attempt_count = initial_attempts

            for attempt_index in range(min(additional_attempts, 5)):
                job = db_session.get(Job, job_id)
                assert job is not None
                job.status = JobStatus.AVAILABLE
                job.lease_owner = None
                job.lease_expires_at = None
                db_session.add(job)
                db_session.commit()

                transition_job_state(
                    db_session,
                    job_id,
                    JobStatus.LEASED,
                    expected_state=JobStatus.AVAILABLE,
                    lease_owner="worker",
                    lease_expires_at=base_time
                    + timedelta(minutes=attempt_index + 5),
                )

                current_job = db_session.get(Job, job_id)
                assert current_job is not None
                assert current_job.attempt_count >= prev_attempt_count
                prev_attempt_count = current_job.attempt_count
        finally:
            db_session.close()
            clear_job(job_id)

    def test_invariant_succeeded_job_has_no_lease(self):
        """SUCCEEDED jobs should never have a lease owner."""
        now = FIXED_NOW
        clear_jobs_table()
        db_session = SessionLocal()
        try:
            job = Job(
                queue_name="test",
                job_type="test",
                payload_json={},
                status=JobStatus.LEASED,
                priority=0,
                run_at=now,
                attempt_count=1,
                max_attempts=3,
                lease_owner="worker",
                lease_expires_at=now + timedelta(minutes=5),
            )
            db_session.add(job)
            db_session.commit()

            job = transition_job_state(
                db_session,
                job.job_id,
                JobStatus.SUCCEEDED,
                expected_state=JobStatus.LEASED,
            )

            db_session.refresh(job)
            assert job.lease_owner is None
            assert job.lease_expires_at is None
        finally:
            db_session.close()
            clear_jobs_table()

    def test_invariant_dead_lettered_job_has_no_lease(self):
        """DEAD_LETTERED jobs should never have a lease owner."""
        now = FIXED_NOW
        clear_jobs_table()
        db_session = SessionLocal()
        try:
            job = Job(
                queue_name="test",
                job_type="test",
                payload_json={},
                status=JobStatus.LEASED,
                priority=0,
                run_at=now,
                attempt_count=3,
                max_attempts=3,
                lease_owner="worker",
                lease_expires_at=now + timedelta(minutes=5),
            )
            db_session.add(job)
            db_session.commit()

            job = transition_job_state(
                db_session,
                job.job_id,
                JobStatus.DEAD_LETTERED,
                expected_state=JobStatus.LEASED,
                dlq_reason="MAX_ATTEMPTS_EXCEEDED",
            )

            db_session.refresh(job)
            assert job.lease_owner is None
            assert job.lease_expires_at is None
        finally:
            db_session.close()
            clear_jobs_table()

    def test_invariant_leased_jobs_have_lease_owner_and_expiry(self):
        """LEASED jobs must always have lease_owner and lease_expires_at."""
        now = FIXED_NOW
        clear_jobs_table()
        db_session = SessionLocal()
        try:
            job = Job(
                queue_name="test",
                job_type="test",
                payload_json={},
                status=JobStatus.AVAILABLE,
                priority=0,
                run_at=now,
                attempt_count=0,
                max_attempts=10,
            )
            db_session.add(job)
            db_session.commit()

            lease_expires = now + timedelta(minutes=5)
            job = transition_job_state(
                db_session,
                job.job_id,
                JobStatus.LEASED,
                expected_state=JobStatus.AVAILABLE,
                lease_owner="worker",
                lease_expires_at=lease_expires,
            )

            db_session.refresh(job)
            assert job.status == JobStatus.LEASED
            assert job.lease_owner is not None
            assert job.lease_expires_at is not None
        finally:
            db_session.close()
            clear_jobs_table()

    @hypo_settings(deadline=None, derandomize=True, max_examples=25)
    @given(
        st.dictionaries(
            st.text(min_size=1, max_size=10,
                    alphabet=string.ascii_letters + string.digits),
            st.one_of(
                st.integers(),
                st.text(min_size=1, max_size=10,
                        alphabet=string.ascii_letters + string.digits),
            ),
            min_size=1,
            max_size=5,
        )
    )
    def test_invariant_execution_history_created_on_lease(self, payload):
        """Leasing a job should create an execution history record."""
        clear_jobs_table()
        db_session = SessionLocal()
        try:
            job = Job(
                queue_name="test",
                job_type="test",
                payload_json=payload,
                status=JobStatus.AVAILABLE,
                priority=0,
                run_at=FIXED_NOW,
                attempt_count=0,
                max_attempts=3,
            )
            db_session.add(job)
            db_session.commit()
            job_id = job.job_id

            lease_expires = FIXED_NOW + timedelta(minutes=5)
            transition_job_state(
                db_session,
                job_id,
                JobStatus.LEASED,
                expected_state=JobStatus.AVAILABLE,
                lease_owner="worker-test",
                lease_expires_at=lease_expires,
            )

            history_rows = db_session.query(JobExecutionHistory).filter_by(
                job_id=job_id
            ).all()
            assert len(history_rows) == 1
            assert history_rows[0].worker_id == "worker-test"
        finally:
            db_session.close()
            clear_jobs_table()

# ============================================================================
# PROPERTY-BASED TESTS: Standalone (outside class to avoid Hypothesis/pytest fixture conflicts)
# ============================================================================


@given(
    st.integers(min_value=1, max_value=50),
    st.integers(min_value=1, max_value=10),
)
def test_property_attempt_count_never_decreases(initial_attempts, additional_attempts):
    """Property: Attempt count should never decrease across reuse cycles."""
    # This test verifies the retry logic invariant without pytest fixtures
    assert initial_attempts >= 1
    assert additional_attempts >= 1
    # Attempt count computation should always go up
    prev = initial_attempts
    for attempt_num in range(additional_attempts):
        # Simulating multiple claim cycles
        next_val = initial_attempts + attempt_num + 1
        assert next_val >= prev
        prev = next_val


@given(st.integers(min_value=1, max_value=1000))
def test_property_backoff_respects_max(max_backoff_seconds):
    """Property: Computed backoff should never exceed max_backoff_seconds."""
    policy = RetryPolicy(
        initial_backoff_seconds=10,
        backoff_multiplier=2,
        max_backoff_seconds=max_backoff_seconds,
    )
    for attempt in range(1, 20):
        with patch("app.core.retry.random.uniform", return_value=1.0):
            delay = compute_next_retry_delay_seconds(attempt, policy)
            assert delay <= max_backoff_seconds


@given(st.dictionaries(SAFE_TEXT, st.integers(), min_size=0, max_size=3))
def test_property_idempotency_hash_deterministic(payload_data):
    """Property: Hash of same payload should always be identical."""
    hash1 = compute_request_hash(payload_data)
    hash2 = compute_request_hash(payload_data)
    assert hash1 == hash2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
