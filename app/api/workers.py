"""Worker API endpoints for claiming and processing jobs."""

from datetime import datetime, timedelta, timezone
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.metrics import (
    CLAIM_LATENCY_SECONDS,
    END_TO_END_LATENCY_SECONDS,
    JOBS_CLAIMED_TOTAL,
    JOBS_DEAD_LETTERED_TOTAL,
    JOBS_FAILED_TOTAL,
    JOBS_RETRIED_TOTAL,
    JOBS_SUCCEEDED_TOTAL,
    LEASE_EXPIRATIONS_TOTAL,
    refresh_queue_metrics,
    refresh_queue_metrics_for_jobs,
)
from app.core.retry import compute_next_retry_delay_seconds, resolve_retry_policy
from app.core.state import transition_job_state, LeaseError, InvalidTransition
from app.db import SessionLocal
from app.models import Job, JobStatus
from app.models import JobExecutionHistory
from app.schemas import (
    ClaimedJobInfo,
    ErrorResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    FailureRequest,
    FailureResponse,
    SuccessRequest,
    SuccessResponse,
    WorkerClaimRequest,
    WorkerClaimResponse,
)
import uuid as _uuid

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post(
    "/worker/claim",
    response_model=WorkerClaimResponse,
    summary="Claim jobs for processing",
    description="""
Atomically claim jobs from one or more queues for a worker to process.

## Lease-Based Ownership

Jobs are assigned to workers via a **lease** mechanism tracked by worker ID and expiration time:

1. Worker calls `POST /api/worker/claim` with queue names and optional limit
2. Scheduler atomically transitions eligible jobs to `LEASED` status, recording the `workerId` and expiration
3. Each job gets a lease valid for `LEASE_DURATION_SECONDS`
4. Worker MUST either:
   - Call `POST /api/worker/jobs/{job_id}/heartbeat` periodically to extend the lease
   - Call `POST /api/worker/jobs/{job_id}/success` to mark job as completed
   - Call `POST /api/worker/jobs/{job_id}/failure` to report an error
5. If lease expires before completion, job may be reclaimed by another worker (recovery)

Ownership is verified via **worker ID + lease expiration time**. Only the worker who claimed the job 
(authenticated by `workerId` in requests) can act on it while the lease is valid.

## Claim Eligibility

Jobs are claimed if they match ANY of:

- Status `AVAILABLE` (ready now)
- Status `PENDING` with `runAt` <= now (scheduled became available)
- Status `RETRY_WAIT` with `runAt` <= now (retry ready)
- Status `LEASED` with expired lease (recovery from dead worker)

## Ordering

Jobs are claimed in priority order (highest first), then by creation time (FIFO within priority).

## Limits

- `limit: N` means claim at most N jobs (N >= 1)
- Default limit is 2 jobs per call

## Return Value

Returns up to `limit` claimed jobs with:

- Full job metadata (type, payload, queue, attempt number)
- `leaseExpiresAt` timestamp (when lease expires)
- Worker proves ownership in subsequent heartbeat/ack calls by providing its `workerId`
    """,
    response_description="List of claimed jobs with lease expiration times",
)
def claim_jobs(
    req: WorkerClaimRequest, db: Session = Depends(get_db)
) -> WorkerClaimResponse:
    """Claim available jobs for processing.

    This implements Phase 5 of the project plan:
    - Selects eligible jobs (AVAILABLE or jobs with expired leases)
    - Uses FOR UPDATE SKIP LOCKED to prevent concurrent race conditions
    - Atomically transitions each to LEASED with the worker_id
    - Sets lease_expires_at based on LEASE_DURATION_SECONDS config
    - Inserts execution history records
    - Returns claimed jobs with lease expiration times

    Only the worker who claimed the job (authenticated by workerId) can later heartbeat/ack it while lease is valid.
    """

    started_at = perf_counter()
    now = datetime.now(timezone.utc)
    lease_expires_at = now + timedelta(seconds=settings.lease_duration_seconds)

    # Find eligible jobs: due AVAILABLE/PENDING/RETRY_WAIT or LEASED with expired lease
    # Use FOR UPDATE SKIP LOCKED to allow concurrent claims without blocking
    stmt = (
        select(Job)
        .where(
            and_(
                Job.queue_name.in_(req.queue_names),
                or_(
                    # Freshly available jobs and due retry/pending jobs
                    and_(
                        Job.status.in_(
                            [
                                JobStatus.AVAILABLE,
                                JobStatus.PENDING,
                                JobStatus.RETRY_WAIT,
                            ]
                        ),
                        Job.run_at <= now,
                    ),
                    # Jobs whose leases have expired (recovery)
                    and_(
                        Job.status == JobStatus.LEASED,
                        Job.lease_expires_at < now,
                    ),
                ),
            )
        )
        .order_by(Job.priority.desc(), Job.created_at)
        .limit(req.limit)
        .with_for_update(skip_locked=True)
    )

    eligible_jobs = db.execute(stmt).scalars().all()

    claimed_jobs_info = []
    touched_queues: set[str] = set()

    for job in eligible_jobs:
        try:
            if (
                job.status == JobStatus.LEASED
                and job.lease_expires_at is not None
                and job.lease_expires_at < now
            ):
                LEASE_EXPIRATIONS_TOTAL.labels(queue_name=job.queue_name).inc()

            # Transition to LEASED, which also:
            # - increments attempt_count
            # - creates an execution history record with worker_id
            # - sets lease fields
            transition_job_state(
                db,
                job.job_id,
                JobStatus.LEASED,
                expected_state=job.status,
                lease_owner=req.worker_id,
                lease_expires_at=lease_expires_at,
            )

            # Ownership is now tracked via worker_id + lease_expires_at
            # Only the current lease owner can heartbeat/ack while lease is valid
            JOBS_CLAIMED_TOTAL.labels(queue_name=job.queue_name).inc()
            touched_queues.add(job.queue_name)

            claimed_jobs_info.append(
                ClaimedJobInfo(
                    job_id=str(job.job_id),
                    queue_name=job.queue_name,
                    job_type=job.job_type,
                    payload=job.payload_json,
                    attempt_number=job.attempt_count,
                    max_attempts=job.max_attempts,
                    lease_expires_at=lease_expires_at,
                )
            )

        except (LeaseError, InvalidTransition):
            # Another worker may have already claimed this job between SELECT and UPDATE
            # Skip it silently (FOR UPDATE SKIP LOCKED should minimize this)
            continue

    db.commit()
    refresh_queue_metrics_for_jobs(db, touched_queues)
    CLAIM_LATENCY_SECONDS.observe(perf_counter() - started_at)

    return WorkerClaimResponse(
        claimed_jobs=claimed_jobs_info,
        total_claimed=len(claimed_jobs_info),
    )


@router.post(
    "/worker/jobs/{job_id}/heartbeat",
    response_model=HeartbeatResponse,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Invalid job ID format",
        },
        404: {
            "model": ErrorResponse,
            "description": "Job not found",
        },
        409: {
            "model": ErrorResponse,
            "description": "Job is not leased, caller is not owner, or lease expired",
        },
    },
    summary="Extend job lease (heartbeat)",
    description="""
Send a heartbeat to extend the lease for an in-progress job.

## Purpose

Workers must periodically heartbeat to prove they are still processing. If a worker fails
without heartbeating, the lease expires and another worker can recover the job.

## Lease Extension

By default, extends the lease by `LEASE_DURATION_SECONDS` (configured server-side).
Optionally specify `extendBySeconds` to extend by a custom duration.

## Ownership Verification

Only the worker that claimed the job (authenticated by `workerId`) can heartbeat.
Scheduler will reject heartbeats from unauthorized workers or if lease is expired.

## Failure Cases

Returns 409 Conflict if:

- Job is not in `LEASED` status
- `workerId` doesn't match the lease owner
- Lease has already expired
    """,
    response_description="New lease expiration time",
)
def heartbeat_job(
    job_id: str, req: HeartbeatRequest, db: Session = Depends(get_db)
) -> HeartbeatResponse:
    """Extend the lease for a job. Only current lease owner may extend while lease still valid."""

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id"
        )

    now = datetime.now(timezone.utc)

    stmt = select(Job).where(Job.job_id == job_uuid).with_for_update()
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found"
        )

    if job.status != JobStatus.LEASED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="job not leased"
        )

    if job.lease_owner != req.worker_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="not lease owner"
        )

    if job.lease_expires_at is None or job.lease_expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="lease expired"
        )

    extend_by = req.extend_by_seconds or settings.lease_duration_seconds
    base_expiry = max(now, job.lease_expires_at)
    new_expiry = base_expiry + timedelta(seconds=extend_by)
    job.lease_expires_at = new_expiry

    # update latest execution history row: increment heartbeat_count and adjust lease_expired_at
    eh = (
        db.query(JobExecutionHistory)
        .filter_by(job_id=job.job_id)
        .order_by(JobExecutionHistory.attempt_number.desc())
        .first()
    )
    if eh:
        eh.heartbeat_count = (eh.heartbeat_count or 0) + 1
        eh.lease_expired_at = new_expiry
        db.add(eh)

    db.add(job)
    db.commit()
    refresh_queue_metrics(db, job.queue_name)

    return HeartbeatResponse(jobId=str(job.job_id), leaseExpiresAt=job.lease_expires_at)


@router.post(
    "/worker/jobs/{job_id}/success",
    response_model=SuccessResponse,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Invalid job ID format",
        },
        404: {
            "model": ErrorResponse,
            "description": "Job not found",
        },
        409: {
            "model": ErrorResponse,
            "description": "Job is not leased, caller is not owner, lease expired, or transition is invalid",
        },
    },
    summary="Mark job as successfully completed",
    description="""
Report that a job was successfully processed and completed.

## Completion

Transitions the job to `SUCCEEDED` status and records:

- Completion timestamp
- Execution history with status `SUCCEEDED`

V1 does not persist worker result payloads; store result artifacts in an external
system and include references in the original job payload when needed.

## Acknowledgment

Only the current lease owner (the worker who claimed the job) can report success.
Scheduler verifies the `workerId` matches the lease owner.

## Metrics

Increments:

- `scheduler_jobs_succeeded_total` counter (by queue)
- `scheduler_job_end_to_end_latency_seconds` histogram (by outcome)

## Failure Cases

Returns 409 Conflict if:

- Job is not in `LEASED` status
- `workerId` doesn't match the lease owner
- Lease has expired
    """,
    response_description="Job marked as succeeded with completion timestamp",
)
def success_job(
    job_id: str, req: SuccessRequest, db: Session = Depends(get_db)
) -> SuccessResponse:
    """Mark a leased job as succeeded. Only current lease owner can ack success while lease valid."""

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id"
        )

    now = datetime.now(timezone.utc)

    # Verify job exists and check basic conditions before state transition
    stmt = select(Job).where(Job.job_id == job_uuid).with_for_update()
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found"
        )

    if job.status != JobStatus.LEASED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="job not leased"
        )

    if job.lease_owner != req.worker_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="not lease owner"
        )

    if job.lease_expires_at is None or job.lease_expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="lease expired"
        )

    # Use transition helper to perform state transition
    try:
        job = transition_job_state(
            db,
            job_uuid,
            JobStatus.SUCCEEDED,
            expected_state=JobStatus.LEASED,
            lease_owner=req.worker_id,
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found"
        )
    except LeaseError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="not lease owner"
        )
    except InvalidTransition as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(e))

    # update latest execution history
    eh = (
        db.query(JobExecutionHistory)
        .filter_by(job_id=job.job_id)
        .order_by(JobExecutionHistory.attempt_number.desc())
        .first()
    )
    if eh:
        eh.finished_at = now
        eh.result_status = "SUCCEEDED"
        db.add(eh)

    db.commit()

    JOBS_SUCCEEDED_TOTAL.labels(queue_name=job.queue_name).inc()
    END_TO_END_LATENCY_SECONDS.labels(outcome="succeeded").observe(
        (now - job.created_at).total_seconds()
    )
    refresh_queue_metrics(db, job.queue_name)

    return SuccessResponse(
        jobId=str(job.job_id), status=job.status.value, completedAt=job.completed_at
    )


@router.post(
    "/worker/jobs/{job_id}/failure",
    response_model=FailureResponse,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Invalid job ID format",
        },
        404: {
            "model": ErrorResponse,
            "description": "Job not found",
        },
        409: {
            "model": ErrorResponse,
            "description": "Job is not leased, caller is not owner, or lease expired",
        },
    },
    summary="Report job processing failure",
    description="""
Report that a job failed during processing.

## Failure Handling

Scheduler automatically decides whether to retry or dead-letter based on:

1. **Failure Type**: `TRANSIENT` or `PERMANENT`
2. **Attempt Count**: Has the job exceeded `maxAttempts`?

## Retry Logic

**Transient Failure** (recoverable):

- If `attemptCount < maxAttempts`: Job transitions to `RETRY_WAIT` status
- Scheduled for retry at: `now + backoff_delay(attemptCount, retryPolicy)`
- Exponential backoff with jitter (configurable per queue/job type)
- Returned in response as `nextRunAt`

**Permanent Failure** (unrecoverable) OR **Max Attempts Exceeded**:

- Job transitions to `DEAD_LETTERED` status
- Moved to Dead Letter Queue (DLQ)
- Can be manually inspected or requeued via admin API
- `nextRunAt` is null

## Error Information

Capture details for debugging:

- `failureType`: `TRANSIENT` or `PERMANENT`
- `errorCode`: Machine-readable error category (e.g., `TIMEOUT`, `VALIDATION_ERROR`)
- `errorMessage`: Human-readable error description

## Acknowledgment

Only the current lease owner can report failure.

## Metrics

Increments:

- `scheduler_jobs_failed_total` (by failure type)
- `scheduler_jobs_retried_total` (if transient)
- `scheduler_jobs_dead_lettered_total` (if permanent/max attempts)
    """,
    response_description="Failure processed; job either scheduled for retry or dead-lettered",
)
def failure_job(
    job_id: str, req: FailureRequest, db: Session = Depends(get_db)
) -> FailureResponse:
    """Mark a leased job as failed. Handles transient retries with backoff or permanent DLQ move."""

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id"
        )

    now = datetime.now(timezone.utc)

    stmt = select(Job).where(Job.job_id == job_uuid).with_for_update()
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found"
        )

    if job.status != JobStatus.LEASED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="job not leased"
        )

    if job.lease_owner != req.worker_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="not lease owner"
        )

    if job.lease_expires_at is None or job.lease_expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="lease expired"
        )

    # classify failure
    failure_type = req.failure_type.upper()

    # If permanent or no attempts remain -> DLQ
    attempts_after = job.attempt_count or 0
    at_max = attempts_after >= job.max_attempts

    if failure_type == "PERMANENT" or at_max:
        # move to DLQ
        job = transition_job_state(
            db,
            job.job_id,
            JobStatus.DEAD_LETTERED,
            expected_state=JobStatus.LEASED,
            lease_owner=req.worker_id,
            dlq_reason=(req.error_code or "PERMANENT_FAILURE"),
        )
        # update execution history
        eh = (
            db.query(JobExecutionHistory)
            .filter_by(job_id=job.job_id)
            .order_by(JobExecutionHistory.attempt_number.desc())
            .first()
        )
        if eh:
            eh.finished_at = now
            eh.result_status = "DEAD_LETTERED"
            eh.error_code = req.error_code
            eh.error_message = req.error_message
            db.add(eh)

        db.commit()

        JOBS_FAILED_TOTAL.labels(
            queue_name=job.queue_name, failure_type=failure_type
        ).inc()
        JOBS_DEAD_LETTERED_TOTAL.labels(
            queue_name=job.queue_name,
            reason="max_attempts"
            if at_max and failure_type != "PERMANENT"
            else "permanent",
        ).inc()
        END_TO_END_LATENCY_SECONDS.labels(outcome="dead_lettered").observe(
            (now - job.created_at).total_seconds()
        )
        refresh_queue_metrics(db, job.queue_name)

        return FailureResponse(
            jobId=str(job.job_id),
            status=job.status.value,
            attemptCount=job.attempt_count,
            nextRunAt=None,
        )

    # transient failure -> schedule retry using resolved retry policy
    attempt_num = job.attempt_count or 0
    retry_policy = resolve_retry_policy(job.queue_name, job.job_type)
    delay = compute_next_retry_delay_seconds(attempt_num, retry_policy)
    next_run = now + timedelta(seconds=delay)

    # mark RETRY_WAIT and set run_at
    job = transition_job_state(
        db,
        job.job_id,
        JobStatus.RETRY_WAIT,
        expected_state=JobStatus.LEASED,
        lease_owner=req.worker_id,
        error_code=req.error_code,
        error_message=req.error_message,
    )
    job.run_at = next_run
    db.add(job)

    # update execution history
    eh = (
        db.query(JobExecutionHistory)
        .filter_by(job_id=job.job_id)
        .order_by(JobExecutionHistory.attempt_number.desc())
        .first()
    )
    if eh:
        eh.finished_at = now
        eh.result_status = "RETRY_WAIT"
        eh.error_code = req.error_code
        eh.error_message = req.error_message
        eh.next_retry_at = next_run
        db.add(eh)

    db.commit()

    JOBS_FAILED_TOTAL.labels(queue_name=job.queue_name,
                             failure_type=failure_type).inc()
    JOBS_RETRIED_TOTAL.labels(queue_name=job.queue_name).inc()
    refresh_queue_metrics(db, job.queue_name)

    return FailureResponse(
        jobId=str(job.job_id),
        status=job.status.value,
        attemptCount=job.attempt_count,
        nextRunAt=next_run,
    )
