"""Integration tests for the worker claim API (`POST /api/worker/claim`)."""

import uuid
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


def lease_job(db_session, job: Job, worker_id: str, expires_in_seconds: int = 60) -> None:
    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=job.status,
        lease_owner=worker_id,
        lease_expires_at=datetime.now(
            timezone.utc) + timedelta(seconds=expires_in_seconds),
    )
    db_session.commit()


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
    assert all(job["leaseExpiresAt"] for job in body["claimedJobs"])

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


def test_worker_claim_rejects_empty_queue_list():
    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-2", "queueNames": [], "limit": 1},
    )

    assert response.status_code == 422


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
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )

    db_session.refresh(job)
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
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


def test_worker_claims_due_retry_wait_jobs(db_session):
    job = make_job(
        db_session,
        queue_name="retries",
        job_type="retry_due",
        payload_json={"id": "retry-1"},
        status=JobStatus.RETRY_WAIT,
        run_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-retry",
              "queueNames": ["retries"], "limit": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 1
    assert body["claimedJobs"][0]["jobId"] == str(job.job_id)

    db_session.refresh(job)
    assert job.status == JobStatus.LEASED
    assert job.lease_owner == "worker-retry"


def test_worker_claims_due_pending_jobs(db_session):
    job = make_job(
        db_session,
        queue_name="pending",
        job_type="pending_due",
        payload_json={"id": "pending-1"},
        status=JobStatus.PENDING,
        run_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )

    response = client.post(
        "/api/worker/claim",
        json={"workerId": "worker-pending",
              "queueNames": ["pending"], "limit": 1},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["totalClaimed"] == 1
    assert body["claimedJobs"][0]["jobId"] == str(job.job_id)

    db_session.refresh(job)
    assert job.status == JobStatus.LEASED
    assert job.lease_owner == "worker-pending"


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


def test_worker_heartbeat_extends_lease_without_shortening_it(db_session):
    job = make_job(
        db_session,
        queue_name="heartbeats",
        job_type="long_running_task",
        payload_json={"task": "keep_alive"},
    )
    original_expiry = datetime.now(timezone.utc) + timedelta(minutes=5)
    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-heartbeat",
        lease_expires_at=original_expiry,
    )
    db_session.commit()

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/heartbeat",
        json={"workerId": "worker-heartbeat", "extendBySeconds": 30},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)

    db_session.refresh(job)
    assert job.lease_owner == "worker-heartbeat"
    assert job.lease_expires_at >= original_expiry

    history_row = db_session.query(JobExecutionHistory).filter_by(
        job_id=job.job_id
    ).one()
    assert history_row.heartbeat_count == 1
    assert history_row.lease_expired_at == job.lease_expires_at


def test_worker_heartbeat_rejects_non_owner(db_session):
    job = make_job(
        db_session,
        queue_name="heartbeats",
        job_type="wrong_owner",
        payload_json={"task": "guard"},
    )
    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-a",
        lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
    )
    db_session.commit()

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/heartbeat",
        json={"workerId": "worker-b", "extendBySeconds": 30},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "not lease owner"


def test_worker_heartbeat_rejects_expired_lease(db_session):
    job = make_job(
        db_session,
        queue_name="heartbeats",
        job_type="expired_lease",
        payload_json={"task": "too_late"},
    )
    transition_job_state(
        db_session,
        job.job_id,
        JobStatus.LEASED,
        expected_state=JobStatus.AVAILABLE,
        lease_owner="worker-expired",
        lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )
    db_session.commit()

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/heartbeat",
        json={"workerId": "worker-expired", "extendBySeconds": 30},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "lease expired"


def test_worker_heartbeat_rejects_invalid_id():
    response = client.post(
        "/api/worker/jobs/not-a-uuid/heartbeat",
        json={"workerId": "worker-x"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid job id"


def test_worker_heartbeat_rejects_missing_job_id(db_session):
    response = client.post(
        f"/api/worker/jobs/{uuid.uuid4()}/heartbeat",
        json={"workerId": "worker-x"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


def test_worker_heartbeat_rejects_non_leased_job(db_session):
    job = make_job(
        db_session,
        queue_name="heartbeats",
        job_type="not_leased",
        payload_json={"task": "guard"},
    )

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/heartbeat",
        json={"workerId": "worker-a"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "job not leased"


def test_worker_success_marks_job_succeeded_and_updates_history(db_session):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="complete_me",
        payload_json={"task": "done"},
    )
    lease_job(db_session, job, "worker-success", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)
    assert body["status"] == JobStatus.SUCCEEDED.value

    db_session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED
    assert job.lease_owner is None
    assert job.lease_expires_at is None
    assert job.completed_at is not None

    history_row = db_session.query(JobExecutionHistory).filter_by(
        job_id=job.job_id
    ).one()
    assert history_row.finished_at is not None
    assert history_row.result_status == "SUCCEEDED"


def test_worker_success_rejects_invalid_id():
    response = client.post(
        "/api/worker/jobs/not-a-uuid/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid job id"


def test_worker_success_rejects_missing_job(db_session):
    response = client.post(
        f"/api/worker/jobs/{uuid.uuid4()}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


def test_worker_success_rejects_non_leased_job(db_session):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="not_leased",
        payload_json={"task": "wait"},
    )

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 409


def test_worker_success_rejects_wrong_owner(db_session):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="wrong_owner",
        payload_json={"task": "owner"},
    )
    lease_job(db_session, job, "worker-owner", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-other"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "not lease owner"


def test_worker_failure_marks_retry_wait_and_sets_next_run(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="transient",
        payload_json={"task": "retry"},
    )
    lease_job(db_session, job, "worker-failure", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={
            "workerId": "worker-failure",
            "failureType": "TRANSIENT",
            "errorCode": "TEMP",
            "errorMessage": "temporary failure",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)
    assert body["status"] == JobStatus.RETRY_WAIT.value
    assert body["attemptCount"] == 1
    assert body["nextRunAt"] is not None

    db_session.refresh(job)
    assert job.status == JobStatus.RETRY_WAIT
    assert job.run_at is not None
    assert job.lease_owner is None
    assert job.lease_expires_at is None

    history_row = db_session.query(JobExecutionHistory).filter_by(
        job_id=job.job_id
    ).one()
    assert history_row.finished_at is not None
    assert history_row.result_status == "RETRY_WAIT"
    assert history_row.next_retry_at is not None


def test_worker_failure_marks_dead_lettered_for_permanent_failure(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="permanent",
        payload_json={"task": "dlq"},
    )
    lease_job(db_session, job, "worker-dlq", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={
            "workerId": "worker-dlq",
            "failureType": "PERMANENT",
            "errorCode": "BAD_INPUT",
            "errorMessage": "cannot process",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == JobStatus.DEAD_LETTERED.value
    assert body["nextRunAt"] is None

    db_session.refresh(job)
    assert job.status == JobStatus.DEAD_LETTERED
    assert job.dlq_reason == "BAD_INPUT"


def test_worker_failure_marks_dead_lettered_when_attempts_exhausted(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="exhausted",
        payload_json={"task": "stop"},
        max_attempts=1,
    )
    lease_job(db_session, job, "worker-exhausted", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={
            "workerId": "worker-exhausted",
            "failureType": "TRANSIENT",
            "errorCode": "TEMP",
            "errorMessage": "retry budget used up",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == JobStatus.DEAD_LETTERED.value


def test_worker_failure_rejects_invalid_id():
    response = client.post(
        "/api/worker/jobs/not-a-uuid/failure",
        json={"workerId": "worker-failure", "failureType": "TRANSIENT"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid job id"


def test_worker_failure_rejects_missing_job(db_session):
    response = client.post(
        f"/api/worker/jobs/{uuid.uuid4()}/failure",
        json={"workerId": "worker-failure", "failureType": "TRANSIENT"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


def test_worker_failure_rejects_non_leased_job(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="not_leased",
        payload_json={"task": "wait"},
    )

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={"workerId": "worker-failure", "failureType": "TRANSIENT"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "job not leased"


def test_worker_failure_rejects_wrong_owner(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="wrong_owner",
        payload_json={"task": "owner"},
    )
    lease_job(db_session, job, "worker-owner", expires_in_seconds=120)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={"workerId": "worker-other", "failureType": "TRANSIENT"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "not lease owner"


def test_worker_success_rejects_expired_lease(db_session):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="expired_lease",
        payload_json={"task": "timeout"},
    )
    lease_job(db_session, job, "worker-success", expires_in_seconds=-10)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "lease expired"

    db_session.refresh(job)
    assert job.status == JobStatus.LEASED


def test_worker_failure_rejects_expired_lease(db_session):
    job = make_job(
        db_session,
        queue_name="failure",
        job_type="expired_lease",
        payload_json={"task": "timeout"},
    )
    lease_job(db_session, job, "worker-failure", expires_in_seconds=-10)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/failure",
        json={
            "workerId": "worker-failure",
            "failureType": "TRANSIENT",
            "errorCode": "TIMEOUT",
            "errorMessage": "Job took too long",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "lease expired"

    db_session.refresh(job)
    assert job.status == JobStatus.LEASED


def test_worker_success_maps_transition_value_error_to_404(db_session, monkeypatch):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="transition_value_error",
        payload_json={"task": "race"},
    )
    lease_job(db_session, job, "worker-success", expires_in_seconds=120)

    def _raise_value_error(*args, **kwargs):
        raise ValueError("job disappeared")

    monkeypatch.setattr(
        workers_module, "transition_job_state", _raise_value_error)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


def test_worker_success_maps_transition_lease_error_to_409(db_session, monkeypatch):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="transition_lease_error",
        payload_json={"task": "race"},
    )
    lease_job(db_session, job, "worker-success", expires_in_seconds=120)

    def _raise_lease_error(*args, **kwargs):
        raise workers_module.LeaseError("owner changed")

    monkeypatch.setattr(
        workers_module, "transition_job_state", _raise_lease_error)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "not lease owner"


def test_worker_success_maps_transition_invalid_transition_to_409(db_session, monkeypatch):
    job = make_job(
        db_session,
        queue_name="success",
        job_type="transition_invalid",
        payload_json={"task": "race"},
    )
    lease_job(db_session, job, "worker-success", expires_in_seconds=120)

    def _raise_invalid_transition(*args, **kwargs):
        raise InvalidTransition("expected LEASED, current RETRY_WAIT")

    monkeypatch.setattr(workers_module, "transition_job_state",
                        _raise_invalid_transition)

    response = client.post(
        f"/api/worker/jobs/{job.job_id}/success",
        json={"workerId": "worker-success"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "expected LEASED, current RETRY_WAIT"


def test_dlq_requeue_restores_dead_lettered_job_to_available(db_session):
    job = make_job(
        db_session,
        queue_name="dlq",
        job_type="bad_payload",
        payload_json={"task": "retry_later"},
        status=JobStatus.DEAD_LETTERED,
        attempt_count=3,
        max_attempts=3,
        dlq_reason="BAD_INPUT",
        completed_at=datetime.now(timezone.utc),
    )

    response = client.post(f"/api/dlq/jobs/{job.job_id}/requeue")

    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)
    assert body["status"] == JobStatus.AVAILABLE.value
    assert body["attemptCount"] == 0

    db_session.refresh(job)
    assert job.status == JobStatus.AVAILABLE
    assert job.attempt_count == 0
    assert job.completed_at is None
    assert job.dlq_reason is None


def test_dlq_requeue_rejects_non_dead_lettered_job(db_session):
    job = make_job(
        db_session,
        queue_name="dlq",
        job_type="not_dlq",
        payload_json={"task": "already_ok"},
        status=JobStatus.AVAILABLE,
    )

    response = client.post(f"/api/dlq/jobs/{job.job_id}/requeue")

    assert response.status_code == 409
    assert response.json()["detail"] == "job is not dead-lettered"


def test_dlq_requeue_invalid_job_id_returns_400(db_session):
    response = client.post("/api/dlq/jobs/not-a-uuid/requeue")
    assert response.status_code == 400
    assert response.json()["detail"] == "invalid job id"


def test_dlq_requeue_not_found_returns_404(db_session):
    import uuid

    missing = uuid.uuid4()
    response = client.post(f"/api/dlq/jobs/{missing}/requeue")
    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"
