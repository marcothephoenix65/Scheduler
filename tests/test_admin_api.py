"""Integration tests for admin/inspection API endpoints."""

from datetime import datetime, timedelta, timezone
import uuid

from fastapi.testclient import TestClient
from fastapi import HTTPException
import pytest

from app.api.admin import requeue_dlq_job
from app.main import app
from app.models import Job, JobStatus, JobExecutionHistory

client = TestClient(app)


def make_job(db_session, **kwargs):
    """Helper to create a job in the database."""
    defaults = {
        "queue_name": "test_queue",
        "job_type": "test_job",
        "payload_json": {"task": "test"},
        "status": JobStatus.AVAILABLE,
        "max_attempts": 3,
        "priority": 0,
    }
    # If status is LEASED, ensure lease fields are set
    if kwargs.get("status") == JobStatus.LEASED:
        if "lease_owner" not in kwargs:
            kwargs["lease_owner"] = "test-worker"
        if "lease_expires_at" not in kwargs:
            kwargs["lease_expires_at"] = datetime.now(
                timezone.utc) + timedelta(seconds=120)

    defaults.update(kwargs)
    job = Job(**defaults)
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    return job


def make_execution_history(db_session, job_id, attempt_number=1, **kwargs):
    """Helper to create execution history."""
    now = datetime.now(timezone.utc)
    defaults = {
        "job_id": job_id,
        "attempt_number": attempt_number,
        "worker_id": "test-worker",  # worker_id is NOT NULL
        "leased_at": now,  # leased_at is NOT NULL
        # lease_expired_at is NOT NULL
        "lease_expired_at": now + timedelta(seconds=120),
        # started_at is NOT NULL
        "started_at": now + timedelta(seconds=10),
        "result_status": None,
        "error_code": None,
        "error_message": None,
        "finished_at": None,
    }
    defaults.update(kwargs)
    eh = JobExecutionHistory(**defaults)
    db_session.add(eh)
    db_session.commit()
    return eh


# ============================================================================
# GET /api/jobs/{job_id} - Job Detail Tests
# ============================================================================

def test_get_job_detail_success(db_session):
    """Get detailed job information."""
    job = make_job(db_session, queue_name="emails", job_type="send_email")
    make_execution_history(db_session, job.job_id, attempt_number=1)

    response = client.get(f"/api/jobs/{job.job_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)
    assert body["queueName"] == "emails"
    assert body["jobType"] == "send_email"
    assert body["status"] == "AVAILABLE"
    assert len(body["executionHistory"]) == 1


def test_get_job_detail_with_full_history(db_session):
    """Get job detail with multiple execution attempts."""
    job = make_job(
        db_session,
        status=JobStatus.DEAD_LETTERED,
        attempt_count=3,
        dlq_reason="MAX_ATTEMPTS_EXCEEDED",
        last_error_code="TIMEOUT",
        last_error_message="Job timed out",
    )
    make_execution_history(db_session, job.job_id,
                           attempt_number=1, result_status="RETRY_WAIT")
    make_execution_history(db_session, job.job_id,
                           attempt_number=2, result_status="RETRY_WAIT")
    make_execution_history(
        db_session,
        job.job_id,
        attempt_number=3,
        result_status="DEAD_LETTERED",
        error_code="TIMEOUT",
        error_message="Job timed out",
    )

    response = client.get(f"/api/jobs/{job.job_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "DEAD_LETTERED"
    assert body["dlqReason"] == "MAX_ATTEMPTS_EXCEEDED"
    assert body["lastErrorCode"] == "TIMEOUT"
    assert len(body["executionHistory"]) == 3


def test_get_job_detail_no_execution_history(db_session):
    """Get job detail when no execution history exists."""
    job = make_job(db_session, status=JobStatus.PENDING)

    response = client.get(f"/api/jobs/{job.job_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["jobId"] == str(job.job_id)
    assert body["status"] == "PENDING"
    assert body["executionHistory"] == []
    assert body["completedAt"] is None
    assert body["idempotencyKey"] is None


def test_get_job_detail_invalid_uuid(db_session):
    """Invalid UUID format returns 400."""
    response = client.get("/api/jobs/not-a-uuid")
    assert response.status_code == 400
    assert response.json()["detail"] == "invalid job id"


def test_get_job_detail_whitespace_job_id(db_session):
    """Whitespace-only job_id returns 404."""
    response = client.get("/api/jobs/%20%20")
    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


def test_get_job_detail_not_found(db_session):
    """Non-existent job returns 404."""
    missing_id = uuid.uuid4()
    response = client.get(f"/api/jobs/{missing_id}")
    assert response.status_code == 404
    assert response.json()["detail"] == "job not found"


# ============================================================================
# GET /api/jobs - List Jobs Tests
# ============================================================================

def test_list_jobs_empty(db_session):
    """List jobs when none exist."""
    response = client.get("/api/jobs")
    assert response.status_code == 200
    body = response.json()
    assert body["jobs"] == []
    assert body["total"] == 0
    assert body["limit"] == 100
    assert body["offset"] == 0


def test_list_jobs_all(db_session):
    """List all jobs without filters."""
    for i in range(5):
        make_job(db_session, queue_name=f"queue_{i % 2}", job_type="test")

    response = client.get("/api/jobs")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert len(body["jobs"]) == 5


def test_list_jobs_filter_by_queue(db_session):
    """Filter jobs by queue name."""
    make_job(db_session, queue_name="emails", job_type="send")
    make_job(db_session, queue_name="emails", job_type="send")
    make_job(db_session, queue_name="payments", job_type="process")

    response = client.get("/api/jobs?queueName=emails")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert all(j["queueName"] == "emails" for j in body["jobs"])


def test_list_jobs_filter_by_status(db_session):
    """Filter jobs by status."""
    make_job(db_session, status=JobStatus.AVAILABLE)
    make_job(db_session, status=JobStatus.AVAILABLE)
    make_job(db_session, status=JobStatus.SUCCEEDED)
    make_job(db_session, status=JobStatus.DEAD_LETTERED)

    response = client.get("/api/jobs?status=AVAILABLE")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert all(j["status"] == "AVAILABLE" for j in body["jobs"])


def test_list_jobs_filter_by_queue_and_status(db_session):
    """Filter jobs by both queue and status."""
    make_job(db_session, queue_name="q1", status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name="q1", status=JobStatus.SUCCEEDED)
    make_job(db_session, queue_name="q2", status=JobStatus.AVAILABLE)

    response = client.get("/api/jobs?queueName=q1&status=AVAILABLE")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["jobs"][0]["queueName"] == "q1"
    assert body["jobs"][0]["status"] == "AVAILABLE"


def test_list_jobs_pagination(db_session):
    """Pagination works correctly."""
    for i in range(25):
        make_job(db_session)

    # First page
    response = client.get("/api/jobs?limit=10&offset=0")
    assert response.status_code == 200
    body = response.json()
    assert len(body["jobs"]) == 10
    assert body["total"] == 25

    # Second page
    response = client.get("/api/jobs?limit=10&offset=10")
    body = response.json()
    assert len(body["jobs"]) == 10

    # Third page (partial)
    response = client.get("/api/jobs?limit=10&offset=20")
    body = response.json()
    assert len(body["jobs"]) == 5


def test_list_jobs_invalid_status(db_session):
    """Invalid status returns 400."""
    response = client.get("/api/jobs?status=INVALID_STATUS")
    assert response.status_code == 400
    assert "invalid status" in response.json()["detail"]


# ============================================================================
# GET /api/dlq - List Dead-Lettered Jobs Tests
# ============================================================================

def test_list_dlq_empty(db_session):
    """List DLQ when no jobs there."""
    response = client.get("/api/dlq")
    assert response.status_code == 200
    body = response.json()
    assert body["jobs"] == []
    assert body["total"] == 0


def test_list_dlq_all_dead_lettered(db_session):
    """Only dead-lettered jobs appear in DLQ."""
    make_job(db_session, status=JobStatus.DEAD_LETTERED,
             dlq_reason="MAX_ATTEMPTS")
    make_job(db_session, status=JobStatus.DEAD_LETTERED,
             dlq_reason="INVALID_PAYLOAD")
    make_job(db_session, status=JobStatus.AVAILABLE)
    make_job(db_session, status=JobStatus.SUCCEEDED)

    response = client.get("/api/dlq")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert all(j["dlqReason"] is not None for j in body["jobs"])


def test_list_dlq_pagination(db_session):
    """DLQ pagination works."""
    for i in range(15):
        make_job(db_session, status=JobStatus.DEAD_LETTERED,
                 dlq_reason=f"REASON_{i}")

    response = client.get("/api/dlq?limit=5&offset=0")
    body = response.json()
    assert len(body["jobs"]) == 5
    assert body["total"] == 15

    response = client.get("/api/dlq?limit=5&offset=10")
    body = response.json()
    assert len(body["jobs"]) == 5


# ============================================================================
# GET /api/queues/{queue_name}/metrics - Queue Metrics Tests
# ============================================================================

def test_queue_metrics_empty_queue(db_session):
    """Metrics for queue with no jobs."""
    response = client.get("/api/queues/nonexistent/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["queueName"] == "nonexistent"
    assert body["totalJobs"] == 0
    assert body["availableJobs"] == 0
    assert body["oldestAvailableAgeSeconds"] is None


def test_queue_metrics_with_jobs(db_session):
    """Queue metrics aggregates by status."""
    queue = "test_queue"
    make_job(db_session, queue_name=queue, status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name=queue, status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name=queue, status=JobStatus.LEASED)
    make_job(db_session, queue_name=queue, status=JobStatus.SUCCEEDED)
    make_job(db_session, queue_name=queue, status=JobStatus.RETRY_WAIT)
    make_job(db_session, queue_name=queue, status=JobStatus.DEAD_LETTERED)

    response = client.get(f"/api/queues/{queue}/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["queueName"] == queue
    assert body["totalJobs"] == 6
    assert body["availableJobs"] == 2
    assert body["leasedJobs"] == 1
    assert body["succeededJobs"] == 1
    assert body["retryWaitJobs"] == 1
    assert body["deadLetteredJobs"] == 1


def test_queue_metrics_oldest_available_age(db_session):
    """Oldest available job age is calculated."""
    queue = "age_test"
    now = datetime.now(timezone.utc)

    # Create an old available job (should be at least 10+ seconds old)
    old_job = make_job(db_session, queue_name=queue,
                       status=JobStatus.AVAILABLE)
    # Manually set created_at to past
    old_job.created_at = now - timedelta(seconds=30)
    db_session.add(old_job)
    db_session.commit()

    # Create a newer available job
    make_job(db_session, queue_name=queue, status=JobStatus.AVAILABLE)

    response = client.get(f"/api/queues/{queue}/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["availableJobs"] == 2
    # The oldest should be ~30 seconds or close to it
    assert body["oldestAvailableAgeSeconds"] is not None
    assert body["oldestAvailableAgeSeconds"] >= 25


def test_queue_metrics_no_available_jobs(db_session):
    """Metrics when queue has jobs but no available ones."""
    queue = "no_available"
    make_job(db_session, queue_name=queue, status=JobStatus.LEASED)
    make_job(db_session, queue_name=queue, status=JobStatus.SUCCEEDED)

    response = client.get(f"/api/queues/{queue}/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["queueName"] == queue
    assert body["totalJobs"] == 2
    assert body["availableJobs"] == 0
    assert body["oldestAvailableAgeSeconds"] is None


def test_queue_metrics_multiple_queues_isolated(db_session):
    """Metrics only show jobs for the specified queue."""
    make_job(db_session, queue_name="q1", status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name="q1", status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name="q2", status=JobStatus.AVAILABLE)
    make_job(db_session, queue_name="q2", status=JobStatus.LEASED)

    response = client.get("/api/queues/q1/metrics")
    body = response.json()
    assert body["totalJobs"] == 2
    assert body["availableJobs"] == 2

    response = client.get("/api/queues/q2/metrics")
    body = response.json()
    assert body["totalJobs"] == 2
    assert body["availableJobs"] == 1
    assert body["leasedJobs"] == 1


# ============================================================================
# POST /api/dlq/jobs/{job_id}/requeue - DLQ Requeue Tests
# ============================================================================

def test_dlq_requeue_success(db_session):
    """Requeue dead-lettered job back to available."""
    job = make_job(
        db_session,
        status=JobStatus.DEAD_LETTERED,
        attempt_count=3,
        dlq_reason="MAX_ATTEMPTS",
        completed_at=datetime.now(timezone.utc),
    )

    response = requeue_dlq_job(str(job.job_id), db_session)
    assert response.job_id == str(job.job_id)
    assert response.status == "AVAILABLE"
    assert response.attempt_count == 0

    # Verify in DB
    db_session.refresh(job)
    assert job.status == JobStatus.AVAILABLE
    assert job.attempt_count == 0
    assert job.dlq_reason is None
    assert job.completed_at is None
    assert job.lease_owner is None
    assert job.lease_expires_at is None


def test_dlq_requeue_invalid_uuid(db_session):
    """Invalid UUID returns 400."""
    with pytest.raises(HTTPException) as exc_info:
        requeue_dlq_job("not-a-uuid", db_session)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "invalid job id"


def test_dlq_requeue_not_found(db_session):
    """Missing job returns 404."""
    missing_id = uuid.uuid4()

    with pytest.raises(HTTPException) as exc_info:
        requeue_dlq_job(str(missing_id), db_session)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "job not found"


def test_dlq_requeue_not_dead_lettered(db_session):
    """Only dead-lettered jobs can be requeued."""
    job = make_job(db_session, status=JobStatus.AVAILABLE)

    with pytest.raises(HTTPException) as exc_info:
        requeue_dlq_job(str(job.job_id), db_session)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "job is not dead-lettered"


def test_dlq_requeue_pending_job_fails(db_session):
    """Can't requeue pending job."""
    job = make_job(db_session, status=JobStatus.PENDING)

    response = client.post(f"/api/dlq/jobs/{job.job_id}/requeue")
    assert response.status_code == 409


def test_dlq_requeue_succeeded_job_fails(db_session):
    """Can't requeue succeeded job."""
    job = make_job(db_session, status=JobStatus.SUCCEEDED)

    response = client.post(f"/api/dlq/jobs/{job.job_id}/requeue")
    assert response.status_code == 409
