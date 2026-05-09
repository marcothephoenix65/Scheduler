"""End-to-end lifecycle integration tests.

These tests exercise real API flows across enqueue, claim, completion, failure,
DLQ handling, and requeue behavior.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
import threading
import uuid

from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.db import SessionLocal
from app.models import Job, JobStatus


client = TestClient(app)
CONCURRENT_WORKER_COUNT = 10
THREAD_START_TIMEOUT_SECONDS = 15
THREAD_JOIN_TIMEOUT_SECONDS = 60


def _join_threads(threads: list[threading.Thread]) -> None:
    for thread in threads:
        thread.join(timeout=THREAD_JOIN_TIMEOUT_SECONDS)

    assert [thread.name for thread in threads if thread.is_alive()] == []


def _enqueue(
    *,
    queue_name: str,
    job_type: str,
    payload: dict,
    max_attempts: int = 3,
    run_at: datetime | None = None,
) -> dict:
    data = {
        "queueName": queue_name,
        "jobType": job_type,
        "payload": payload,
        "maxAttempts": max_attempts,
    }
    if run_at is not None:
        data["runAt"] = run_at.isoformat()

    response = client.post("/api/jobs", json=data)
    assert response.status_code == 200
    return response.json()


def _claim(*, worker_id: str, queue_name: str, limit: int = 1) -> dict:
    response = client.post(
        "/api/worker/claim",
        json={"workerId": worker_id, "queueNames": [
            queue_name], "limit": limit},
    )
    assert response.status_code == 200
    return response.json()


def _job_detail(job_id: str) -> dict:
    response = client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200
    return response.json()


def _job_row(db_session, job_id: str) -> Job:
    return db_session.query(Job).filter_by(job_id=uuid.UUID(job_id)).one()


def _force_due_now(db_session, job_id: str) -> None:
    job = _job_row(db_session, job_id)
    job.run_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db_session.add(job)
    db_session.commit()


def _expire_lease_now(db_session, job_id: str) -> None:
    job = _job_row(db_session, job_id)
    job.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db_session.add(job)
    db_session.commit()


def _force_due_now_fresh(job_id: str) -> None:
    session = SessionLocal()
    try:
        job = session.query(Job).filter_by(job_id=uuid.UUID(job_id)).one()
        job.run_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        session.add(job)
        session.commit()
    finally:
        session.close()


def test_lifecycle_happy_path_enqueue_claim_success_inspect(db_session):
    enqueue_body = _enqueue(
        queue_name="life-happy",
        job_type="happy",
        payload={"task": "happy-path"},
    )
    job_id = enqueue_body["jobId"]

    assert enqueue_body["status"] in {"AVAILABLE", "PENDING"}

    claim_body = _claim(worker_id="worker-happy", queue_name="life-happy")
    assert claim_body["totalClaimed"] == 1
    claimed = claim_body["claimedJobs"][0]
    assert claimed["jobId"] == job_id
    assert claimed["attemptNumber"] == 1

    success_resp = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-happy", "resultMetadata": {"ok": True}},
    )
    assert success_resp.status_code == 200
    assert success_resp.json()["status"] == "SUCCEEDED"

    detail = _job_detail(job_id)
    assert detail["status"] == "SUCCEEDED"
    assert detail["attemptCount"] == 1
    assert detail["completedAt"] is not None

    job = _job_row(db_session, job_id)
    assert job.status == JobStatus.SUCCEEDED
    assert job.lease_owner is None
    assert job.lease_expires_at is None

    history = detail["executionHistory"]
    assert len(history) == 1
    assert history[0]["attemptNumber"] == 1
    assert history[0]["resultStatus"] == "SUCCEEDED"


def test_lifecycle_scheduled_job_not_claimable_before_run_at_then_claimable(db_session):
    future_run_at = datetime.now(timezone.utc) + timedelta(minutes=30)
    enqueue_body = _enqueue(
        queue_name="life-scheduled",
        job_type="scheduled",
        payload={"task": "scheduled-path"},
        run_at=future_run_at,
    )
    job_id = enqueue_body["jobId"]

    assert enqueue_body["status"] == "PENDING"

    pre_claim = _claim(worker_id="worker-scheduled",
                       queue_name="life-scheduled")
    assert pre_claim["totalClaimed"] == 0

    _force_due_now(db_session, job_id)

    post_claim = _claim(worker_id="worker-scheduled",
                        queue_name="life-scheduled")
    assert post_claim["totalClaimed"] == 1
    assert post_claim["claimedJobs"][0]["jobId"] == job_id

    success_resp = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-scheduled"},
    )
    assert success_resp.status_code == 200


def test_lifecycle_retry_path_retry_wait_then_second_claim_then_success(db_session):
    enqueue_body = _enqueue(
        queue_name="life-retry",
        job_type="retry",
        payload={"task": "retry-path"},
        max_attempts=3,
    )
    job_id = enqueue_body["jobId"]

    first_claim = _claim(worker_id="worker-retry", queue_name="life-retry")
    assert first_claim["totalClaimed"] == 1
    assert first_claim["claimedJobs"][0]["attemptNumber"] == 1

    failure_resp = client.post(
        f"/api/worker/jobs/{job_id}/failure",
        json={
            "workerId": "worker-retry",
            "failureType": "TRANSIENT",
            "errorCode": "TEMP",
            "errorMessage": "temporary issue",
        },
    )
    assert failure_resp.status_code == 200
    failure_body = failure_resp.json()
    assert failure_body["status"] == "RETRY_WAIT"
    assert failure_body["nextRunAt"] is not None

    retry_wait_job = _job_row(db_session, job_id)
    assert retry_wait_job.status == JobStatus.RETRY_WAIT
    assert retry_wait_job.run_at is not None
    assert retry_wait_job.lease_owner is None
    assert retry_wait_job.lease_expires_at is None

    pre_due_claim = _claim(worker_id="worker-retry", queue_name="life-retry")
    assert pre_due_claim["totalClaimed"] == 0

    _force_due_now(db_session, job_id)

    second_claim = _claim(worker_id="worker-retry", queue_name="life-retry")
    assert second_claim["totalClaimed"] == 1
    assert second_claim["claimedJobs"][0]["jobId"] == job_id
    assert second_claim["claimedJobs"][0]["attemptNumber"] == 2

    success_resp = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-retry"},
    )
    assert success_resp.status_code == 200


@pytest.mark.parametrize(
    "failure_type,max_attempts,error_code",
    [
        ("TRANSIENT", 1, "TEMP"),
        ("PERMANENT", 3, "BAD_INPUT"),
    ],
)
def test_lifecycle_dlq_path_transitions_to_dead_lettered(
    db_session,
    failure_type: str,
    max_attempts: int,
    error_code: str,
):
    enqueue_body = _enqueue(
        queue_name=f"life-dlq-{failure_type.lower()}",
        job_type="dlq",
        payload={"task": "dlq-path", "failureType": failure_type},
        max_attempts=max_attempts,
    )
    job_id = enqueue_body["jobId"]

    claim_body = _claim(
        worker_id=f"worker-dlq-{failure_type.lower()}",
        queue_name=f"life-dlq-{failure_type.lower()}",
    )
    assert claim_body["totalClaimed"] == 1

    failure_resp = client.post(
        f"/api/worker/jobs/{job_id}/failure",
        json={
            "workerId": f"worker-dlq-{failure_type.lower()}",
            "failureType": failure_type,
            "errorCode": error_code,
            "errorMessage": "cannot process",
        },
    )
    assert failure_resp.status_code == 200
    assert failure_resp.json()["status"] == "DEAD_LETTERED"

    detail = _job_detail(job_id)
    assert detail["status"] == "DEAD_LETTERED"
    assert detail["dlqReason"] is not None
    assert detail["completedAt"] is not None

    job = _job_row(db_session, job_id)
    assert job.status == JobStatus.DEAD_LETTERED
    assert job.lease_owner is None
    assert job.lease_expires_at is None


def test_lifecycle_dlq_requeue_resets_fields_and_allows_fresh_attempts(db_session):
    enqueue_body = _enqueue(
        queue_name="life-requeue",
        job_type="requeue",
        payload={"task": "dlq-requeue"},
        max_attempts=3,
    )
    job_id = enqueue_body["jobId"]

    first_claim = _claim(worker_id="worker-requeue", queue_name="life-requeue")
    assert first_claim["totalClaimed"] == 1

    first_failure = client.post(
        f"/api/worker/jobs/{job_id}/failure",
        json={
            "workerId": "worker-requeue",
            "failureType": "TRANSIENT",
            "errorCode": "TEMP",
            "errorMessage": "temporary outage",
        },
    )
    assert first_failure.status_code == 200
    assert first_failure.json()["status"] == "RETRY_WAIT"

    _force_due_now(db_session, job_id)

    second_claim = _claim(worker_id="worker-requeue",
                          queue_name="life-requeue")
    assert second_claim["totalClaimed"] == 1
    assert second_claim["claimedJobs"][0]["attemptNumber"] == 2

    dlq_failure = client.post(
        f"/api/worker/jobs/{job_id}/failure",
        json={
            "workerId": "worker-requeue",
            "failureType": "PERMANENT",
            "errorCode": "BAD_DATA",
            "errorMessage": "invalid payload",
        },
    )
    assert dlq_failure.status_code == 200
    assert dlq_failure.json()["status"] == "DEAD_LETTERED"

    requeue_resp = client.post(f"/api/dlq/jobs/{job_id}/requeue")
    assert requeue_resp.status_code == 200
    requeue_body = requeue_resp.json()
    assert requeue_body["status"] == "AVAILABLE"
    assert requeue_body["attemptCount"] == 0

    requeued_job = _job_row(db_session, job_id)
    assert requeued_job.status == JobStatus.AVAILABLE
    assert requeued_job.attempt_count == 0
    assert requeued_job.dlq_reason is None
    assert requeued_job.lease_owner is None
    assert requeued_job.lease_expires_at is None
    assert requeued_job.completed_at is None
    assert requeued_job.last_error_code is None
    assert requeued_job.last_error_message is None

    post_requeue_claim = _claim(
        worker_id="worker-requeue", queue_name="life-requeue")
    assert post_requeue_claim["totalClaimed"] == 1
    assert post_requeue_claim["claimedJobs"][0]["attemptNumber"] == 1

    success_resp = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-requeue"},
    )
    assert success_resp.status_code == 200
    assert success_resp.json()["status"] == "SUCCEEDED"


def test_crash_recovery_worker_reclaims_after_expiry_then_succeeds(db_session):
    enqueue_body = _enqueue(
        queue_name="life-crash-recovery",
        job_type="crash_before_ack",
        payload={"task": "crash-before-ack"},
    )
    job_id = enqueue_body["jobId"]

    first_claim = _claim(worker_id="worker-1",
                         queue_name="life-crash-recovery")
    assert first_claim["totalClaimed"] == 1
    assert first_claim["claimedJobs"][0]["jobId"] == job_id
    assert first_claim["claimedJobs"][0]["attemptNumber"] == 1

    first_lease_owner = _job_row(db_session, job_id).lease_owner
    assert first_lease_owner == "worker-1"

    _expire_lease_now(db_session, job_id)

    second_claim = _claim(worker_id="worker-2",
                          queue_name="life-crash-recovery")
    assert second_claim["totalClaimed"] == 1
    assert second_claim["claimedJobs"][0]["jobId"] == job_id
    assert second_claim["claimedJobs"][0]["attemptNumber"] == 2

    reclaimed_job = _job_row(db_session, job_id)
    assert reclaimed_job.status == JobStatus.LEASED
    assert reclaimed_job.attempt_count == 2
    assert reclaimed_job.lease_owner == "worker-2"

    success_resp = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-2", "resultMetadata": {"ok": True}},
    )
    assert success_resp.status_code == 200
    assert success_resp.json()["status"] == "SUCCEEDED"

    db_session.expire_all()
    final_job = _job_row(db_session, job_id)
    assert final_job.status == JobStatus.SUCCEEDED
    assert final_job.attempt_count == 2
    assert final_job.lease_owner is None
    assert final_job.lease_expires_at is None


def test_crash_recovery_stale_worker_ack_rejected_after_reclaim(db_session):
    enqueue_body = _enqueue(
        queue_name="life-stale-worker",
        job_type="stale_after_reclaim",
        payload={"task": "stale-worker-after-reclaim"},
    )
    job_id = enqueue_body["jobId"]

    first_claim = _claim(worker_id="worker-1", queue_name="life-stale-worker")
    assert first_claim["totalClaimed"] == 1
    assert first_claim["claimedJobs"][0]["attemptNumber"] == 1

    _expire_lease_now(db_session, job_id)

    second_claim = _claim(worker_id="worker-2", queue_name="life-stale-worker")
    assert second_claim["totalClaimed"] == 1
    assert second_claim["claimedJobs"][0]["attemptNumber"] == 2

    stale_ack = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-1"},
    )
    assert stale_ack.status_code == 409
    assert stale_ack.json()["detail"] == "not lease owner"

    owner_ack = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-2"},
    )
    assert owner_ack.status_code == 200
    assert owner_ack.json()["status"] == "SUCCEEDED"


def test_crash_recovery_late_ack_before_reclaim_rejected_as_expired(db_session):
    enqueue_body = _enqueue(
        queue_name="life-late-ack",
        job_type="late_ack_before_reclaim",
        payload={"task": "late-ack-before-reclaim"},
    )
    job_id = enqueue_body["jobId"]

    first_claim = _claim(worker_id="worker-1", queue_name="life-late-ack")
    assert first_claim["totalClaimed"] == 1
    assert first_claim["claimedJobs"][0]["attemptNumber"] == 1

    _expire_lease_now(db_session, job_id)

    late_ack = client.post(
        f"/api/worker/jobs/{job_id}/success",
        json={"workerId": "worker-1"},
    )
    assert late_ack.status_code == 409
    assert late_ack.json()["detail"] == "lease expired"

    job = _job_row(db_session, job_id)
    assert job.status == JobStatus.LEASED
    assert job.lease_owner == "worker-1"
    assert job.attempt_count == 1


def test_concurrent_same_job_race_only_one_worker_claims_it(db_session):
    enqueue_body = _enqueue(
        queue_name="life-race",
        job_type="race",
        payload={"task": "same-job-race"},
    )
    job_id = enqueue_body["jobId"]

    start_barrier = threading.Barrier(CONCURRENT_WORKER_COUNT)
    results: list[tuple[str, dict]] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker_attempt(worker_index: int) -> None:
        worker_id = f"race-worker-{worker_index}"
        try:
            with TestClient(app) as thread_client:
                start_barrier.wait(timeout=THREAD_START_TIMEOUT_SECONDS)
                response = thread_client.post(
                    "/api/worker/claim",
                    json={"workerId": worker_id, "queueNames": [
                        "life-race"], "limit": 1},
                )
                assert response.status_code == 200
                with lock:
                    results.append((worker_id, response.json()))
        except Exception as exc:
            with lock:
                errors.append(str(exc))

    threads = [
        threading.Thread(
            target=worker_attempt,
            args=(index,),
            name=f"race-worker-{index}",
        )
        for index in range(CONCURRENT_WORKER_COUNT)
    ]
    for thread in threads:
        thread.start()
    _join_threads(threads)

    assert errors == []

    successful_claims = [
        item for item in results if item[1]["totalClaimed"] == 1]
    assert len(successful_claims) == 1
    assert successful_claims[0][1]["claimedJobs"][0]["jobId"] == job_id

    assert sum(item[1]["totalClaimed"] for item in results) == 1

    db_session.expire_all()
    job = _job_row(db_session, job_id)
    assert job.status == JobStatus.LEASED
    assert job.attempt_count == 1
    assert job.lease_owner == successful_claims[0][0]


def test_concurrent_many_jobs_many_workers_all_complete_once(db_session):
    queue_name = "life-bulk"
    job_ids = [
        _enqueue(
            queue_name=queue_name,
            job_type="bulk",
            payload={"task": f"bulk-{index}"},
        )["jobId"]
        for index in range(100)
    ]
    job_id_set = set(job_ids)

    start_barrier = threading.Barrier(CONCURRENT_WORKER_COUNT)
    completed_job_ids: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker_loop(worker_index: int) -> None:
        worker_id = f"bulk-worker-{worker_index}"
        try:
            with TestClient(app) as thread_client:
                start_barrier.wait(timeout=THREAD_START_TIMEOUT_SECONDS)
                while True:
                    claim_response = thread_client.post(
                        "/api/worker/claim",
                        json={"workerId": worker_id, "queueNames": [
                            queue_name], "limit": 1},
                    )
                    assert claim_response.status_code == 200
                    claim_body = claim_response.json()
                    if claim_body["totalClaimed"] == 0:
                        break

                    claimed_job_id = claim_body["claimedJobs"][0]["jobId"]
                    success_response = thread_client.post(
                        f"/api/worker/jobs/{claimed_job_id}/success",
                        json={"workerId": worker_id},
                    )
                    assert success_response.status_code == 200

                    with lock:
                        completed_job_ids.append(claimed_job_id)
        except Exception as exc:
            with lock:
                errors.append(str(exc))

    threads = [
        threading.Thread(
            target=worker_loop,
            args=(index,),
            name=f"bulk-worker-{index}",
        )
        for index in range(CONCURRENT_WORKER_COUNT)
    ]
    for thread in threads:
        thread.start()
    _join_threads(threads)

    assert errors == []
    assert len(completed_job_ids) == 100
    assert set(completed_job_ids) == job_id_set

    db_session.expire_all()
    jobs = db_session.query(Job).filter_by(queue_name=queue_name).all()
    assert len(jobs) == 100
    assert all(job.status == JobStatus.SUCCEEDED for job in jobs)
    assert all(job.attempt_count == 1 for job in jobs)
    assert all(job.lease_owner is None for job in jobs)
    assert all(job.lease_expires_at is None for job in jobs)


def test_concurrent_mixed_retries_eventually_reaches_terminal_state(db_session):
    queue_name = "life-mixed-retries"
    job_ids = [
        _enqueue(
            queue_name=queue_name,
            job_type="mixed-retry",
            payload={"task": f"mixed-{index}"},
            max_attempts=3,
        )["jobId"]
        for index in range(100)
    ]
    job_id_set = set(job_ids)

    planned_outcomes = ["DEAD_LETTER"] * 25 + ["SUCCEED"] * 75
    random.Random(42).shuffle(planned_outcomes)
    outcome_index = 0

    start_barrier = threading.Barrier(CONCURRENT_WORKER_COUNT)
    terminal_outcomes: dict[str, str] = {}
    errors: list[str] = []
    lock = threading.Lock()

    def next_planned_outcome(job_id: str) -> str:
        nonlocal outcome_index
        with lock:
            outcome = terminal_outcomes.get(job_id)
            if outcome is not None:
                return outcome

            if outcome_index >= len(planned_outcomes):
                planned = "SUCCEED"
            else:
                planned = planned_outcomes[outcome_index]
                outcome_index += 1

            terminal_outcomes[job_id] = planned
            return planned

    def worker_loop(worker_index: int) -> None:
        worker_id = f"mixed-worker-{worker_index}"
        try:
            with TestClient(app) as thread_client:
                start_barrier.wait(timeout=THREAD_START_TIMEOUT_SECONDS)
                while True:
                    claim_response = thread_client.post(
                        "/api/worker/claim",
                        json={"workerId": worker_id, "queueNames": [
                            queue_name], "limit": 1},
                    )
                    assert claim_response.status_code == 200
                    claim_body = claim_response.json()
                    if claim_body["totalClaimed"] == 0:
                        break

                    claimed = claim_body["claimedJobs"][0]
                    claimed_job_id = claimed["jobId"]
                    planned = next_planned_outcome(claimed_job_id)

                    if planned == "SUCCEED":
                        success_response = thread_client.post(
                            f"/api/worker/jobs/{claimed_job_id}/success",
                            json={"workerId": worker_id},
                        )
                        assert success_response.status_code == 200
                        with lock:
                            terminal_outcomes[claimed_job_id] = "SUCCEEDED"
                        continue

                    failure_response = thread_client.post(
                        f"/api/worker/jobs/{claimed_job_id}/failure",
                        json={
                            "workerId": worker_id,
                            "failureType": "TRANSIENT",
                            "errorCode": "TEMP",
                            "errorMessage": "transient retry",
                        },
                    )
                    assert failure_response.status_code == 200
                    failure_body = failure_response.json()

                    if failure_body["status"] == "RETRY_WAIT":
                        _force_due_now_fresh(claimed_job_id)
                    else:
                        with lock:
                            terminal_outcomes[claimed_job_id] = "DEAD_LETTERED"
        except Exception as exc:
            with lock:
                errors.append(str(exc))

    threads = [
        threading.Thread(
            target=worker_loop,
            args=(index,),
            name=f"mixed-worker-{index}",
        )
        for index in range(CONCURRENT_WORKER_COUNT)
    ]
    for thread in threads:
        thread.start()
    _join_threads(threads)

    assert errors == []
    assert set(terminal_outcomes) == job_id_set

    db_session.expire_all()
    jobs = db_session.query(Job).filter_by(queue_name=queue_name).all()
    assert len(jobs) == 100
    assert all(job.status in {JobStatus.SUCCEEDED,
               JobStatus.DEAD_LETTERED} for job in jobs)
    assert all(job.attempt_count <= 3 for job in jobs)
    assert all(job.status != JobStatus.LEASED for job in jobs)
    assert all(job.lease_owner is None for job in jobs)
    assert all(job.lease_expires_at is None for job in jobs)
    assert any(job.status == JobStatus.SUCCEEDED for job in jobs)
    assert any(job.status == JobStatus.DEAD_LETTERED for job in jobs)
