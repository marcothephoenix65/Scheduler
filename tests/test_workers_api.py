"""Integration tests for the worker claim API (`POST /api/worker/claim`)."""

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import app.api.workers as workers_module
from app.core.state import InvalidTransition, transition_job_state
from app.main import app
from app.models import Job, JobExecutionHistory, JobStatus


client = TestClient(app)


def make_job(db_session, **overrides) -> Job:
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


def test_worker_claims_available_jobs_in_priority_order_and_records_history(
    db_session,
):
    high_priority = make_job(
        db_session,
        queue_name="emails",
        job_type="send_high",
        payload_json={"id": "high"},
        priority=10,
    )
    low_priority = make_job(
        db_session,
        queue_name="emails",
        job_type="send_low",
        payload_json={"id": "low"},
        priority=1,
    )
    make_job(
        db_session,
        queue_name="emails",
        job_type="send_future",
        payload_json={"id": "future"},
        run_at=datetime.now(timezone.utc) + timedelta(hours=1),
        priority=100,
        status=JobStatus.PENDING,
    )
    make_job(
        db_session,
        queue_name="other",
        job_type="ignore_me",
        payload_json={"id": "other"},
        priority=99,
    )

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-1", "queueNames": ["emails"], "limit": 5},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 2
    assert [job["jobId"] for job in body["claimedJobs"]] == [
        str(high_priority.job_id),
        str(low_priority.job_id),
    ]
    assert [job["attemptNumber"] for job in body["claimedJobs"]] == [1, 1]
    assert all(job["leaseToken"] for job in body["claimedJobs"])

    db_session.refresh(high_priority)
    db_session.refresh(low_priority)
    assert high_priority.status == JobStatus.LEASED
    assert low_priority.status == JobStatus.LEASED
    assert high_priority.lease_owner == "worker-1"
    assert low_priority.lease_owner == "worker-1"
    assert high_priority.attempt_count == 1
    assert low_priority.attempt_count == 1

    history_rows = db_session.query(JobExecutionHistory).order_by(
        JobExecutionHistory.attempt_number
    ).all()
    assert len(history_rows) == 2
    assert [row.worker_id for row in history_rows] == ["worker-1", "worker-1"]


def test_worker_claim_honors_limit_and_queue_filter(db_session):
    first = make_job(
        db_session,
        queue_name="alpha",
        job_type="job_1",
        payload_json={"id": 1},
        priority=5,
    )
    make_job(
        db_session,
        queue_name="alpha",
        job_type="job_2",
        payload_json={"id": 2},
        priority=4,
    )
    make_job(
        db_session,
        queue_name="beta",
        job_type="job_3",
        payload_json={"id": 3},
        priority=100,
    )

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-2", "queueNames": ["alpha"], "limit": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 1
    assert body["claimedJobs"][0]["jobId"] == str(first.job_id)


def test_worker_claim_reclaims_expired_lease(db_session):
    job = make_job(
        db_session,
        queue_name="retries",
        job_type="process_report",
        payload_json={"reportId": 42},
        attempt_count=0,
    )
    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-old",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(seconds=1),
    )

    db_session.refresh(job)
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.add(job)
    db_session.commit()

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-new", "queueNames": ["retries"], "limit": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 1
    claimed = body["claimedJobs"][0]
    assert claimed["jobId"] == str(job.job_id)
    assert claimed["attemptNumber"] == 2

    db_session.refresh(job)
    assert job.status == JobStatus.LEASED
    assert job.lease_owner == "worker-new"
    assert job.attempt_count == 2

    history_rows = db_session.query(
        JobExecutionHistory).filter_by(job_id=job.job_id).all()
    assert len(history_rows) == 2


def test_worker_claim_skips_jobs_that_fail_transition(monkeypatch, db_session):
    first = make_job(
        db_session,
        queue_name="emails",
        job_type="send_first",
        payload_json={"id": "first"},
        priority=10,
    )
    second = make_job(
        db_session,
        queue_name="emails",
        job_type="send_second",
        payload_json={"id": "second"},
        priority=5,
    )

    real_transition_job_state = transition_job_state

    def flaky_transition(session, job_id, new_state, **kwargs):
        if job_id == first.job_id:
            raise InvalidTransition("simulated claim failure")
        return real_transition_job_state(session, job_id, new_state, **kwargs)

    monkeypatch.setattr(
        workers_module, "transition_job_state", flaky_transition)

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-3", "queueNames": ["emails"], "limit": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 1
    assert body["claimedJobs"][0]["jobId"] == str(second.job_id)

    db_session.refresh(first)
    db_session.refresh(second)
    assert first.status == JobStatus.AVAILABLE
    assert second.status == JobStatus.LEASED
