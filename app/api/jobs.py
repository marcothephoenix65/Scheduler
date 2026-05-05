from datetime import datetime, timezone
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.schemas import (
    EnqueueJobRequest,
    EnqueueJobResponse,
    ConflictErrorResponse,
    DlqRequeueResponse,
)
from app.core.idempotency import compute_request_hash
from app.core.metrics import (
    ENQUEUE_LATENCY_SECONDS,
    JOBS_DUPLICATE_ENQUEUE_TOTAL,
    JOBS_ENQUEUED_TOTAL,
    refresh_queue_metrics,
)
from app.db import SessionLocal
from app.models import Job, JobStatus
import uuid as _uuid

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post(
    "/jobs",
    response_model=EnqueueJobResponse,
    status_code=status.HTTP_200_OK,
    responses={
        409: {
            "model": ConflictErrorResponse,
            "description": "Idempotency key conflict: same key with different payload"
        }
    },
    summary="Enqueue a new job",
    description="""
Enqueue a job for asynchronous processing with optional idempotency protection.

## Key Features

- **Immediate or Scheduled**: Set `runAt` to schedule jobs for future execution
- **Idempotent**: Use `idempotencyKey` to safely retry requests without creating duplicates
- **Priority Queues**: Provide `priority` to control job processing order
- **Retry Policy**: Set `maxAttempts` to control failure handling behavior

## Idempotency Behavior

When `idempotencyKey` is provided:

1. **Duplicate Request** (same key + payload): Returns existing job with `deduplicated: true`
2. **Conflicting Request** (same key + different payload): Returns 409 Conflict error
3. **No Key**: Creates new job unconditionally

## Job Lifecycle

- **PENDING**: Scheduled for future execution (if `runAt` is in the future)
- **AVAILABLE**: Ready for worker pickup (runs immediately by default)

## Response Status Codes

- `200`: Job successfully enqueued or deduplicated
- `400`: Invalid request parameters
- `409`: Idempotency key conflict
- `500`: Internal error (rare)
    """,
    response_description="Job successfully enqueued with unique ID and status",
)
def enqueue_job(req: EnqueueJobRequest, db: Session = Depends(get_db)) -> EnqueueJobResponse:
    """Enqueue a job with optional idempotency protection.

    Behavior follows Phase 4 of the project plan:
    - canonicalize payload and compute a request hash
    - if idempotency key exists and matches an existing job with the same hash,
      return the existing job (deduplicated)
    - if idempotency key exists and hashes differ, return 409
    - otherwise insert a new job (AVAILABLE if run_at <= now, else PENDING)
    """

    started_at = perf_counter()
    request_hash = compute_request_hash(req.payload)
    now = datetime.now(timezone.utc)
    run_at = req.run_at or now
    status_val = JobStatus.AVAILABLE if run_at <= now else JobStatus.PENDING

    if req.idempotency_key:
        existing = (
            db.query(Job)
            .filter_by(queue_name=req.queue_name, idempotency_key=req.idempotency_key)
            .one_or_none()
        )
        if existing:
            if existing.request_hash == request_hash:
                JOBS_DUPLICATE_ENQUEUE_TOTAL.labels(
                    queue_name=req.queue_name, outcome="deduplicated"
                ).inc()
                ENQUEUE_LATENCY_SECONDS.observe(perf_counter() - started_at)
                return EnqueueJobResponse(
                    jobId=str(existing.job_id),
                    status=existing.status.value,
                    runAt=existing.run_at,
                    deduplicated=True,
                )
            JOBS_DUPLICATE_ENQUEUE_TOTAL.labels(
                queue_name=req.queue_name, outcome="conflict"
            ).inc()
            ENQUEUE_LATENCY_SECONDS.observe(perf_counter() - started_at)
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=ConflictErrorResponse(
                    detail="Idempotency key conflict",
                    idempotencyKey=req.idempotency_key,
                ).model_dump(by_alias=True),
            )

    job = Job(
        queue_name=req.queue_name,
        job_type=req.job_type,
        payload_json=req.payload,
        run_at=run_at,
        priority=req.priority,
        max_attempts=req.max_attempts,
        idempotency_key=req.idempotency_key,
        request_hash=request_hash,
        status=status_val,
    )

    try:
        db.add(job)
        db.commit()
        db.refresh(job)
        JOBS_ENQUEUED_TOTAL.labels(
            queue_name=job.queue_name, status=job.status.value
        ).inc()
        refresh_queue_metrics(db, job.queue_name)
        ENQUEUE_LATENCY_SECONDS.observe(perf_counter() - started_at)
    except IntegrityError:
        db.rollback()
        # Another request may have inserted the idempotency row concurrently.
        if req.idempotency_key:
            existing = (
                db.query(Job)
                .filter_by(queue_name=req.queue_name, idempotency_key=req.idempotency_key)
                .one()
            )
            if existing.request_hash == request_hash:
                JOBS_DUPLICATE_ENQUEUE_TOTAL.labels(
                    queue_name=req.queue_name, outcome="deduplicated"
                ).inc()
                ENQUEUE_LATENCY_SECONDS.observe(perf_counter() - started_at)
                return EnqueueJobResponse(
                    jobId=str(existing.job_id),
                    status=existing.status.value,
                    runAt=existing.run_at,
                    deduplicated=True,
                )
            JOBS_DUPLICATE_ENQUEUE_TOTAL.labels(
                queue_name=req.queue_name, outcome="conflict"
            ).inc()
            ENQUEUE_LATENCY_SECONDS.observe(perf_counter() - started_at)
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=ConflictErrorResponse(
                    detail="Idempotency key conflict",
                    idempotencyKey=req.idempotency_key,
                ).model_dump(by_alias=True),
            )
        # Otherwise return 500 for unexpected integrity issues so callers
        # receive a JSON error response instead of an unhandled exception.
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error",
                     "error": "INTEGRITY_ERROR"},
        )

    return EnqueueJobResponse(
        jobId=str(job.job_id), status=job.status.value, runAt=job.run_at, deduplicated=False
    )


@router.post(
    "/dlq/jobs/{job_id}/requeue",
    response_model=DlqRequeueResponse,
    summary="Requeue a dead-lettered job",
    description="""
Restore a dead-lettered job back to the queue for reprocessing.

## When to Use

Dead-lettered jobs have exhausted all retry attempts or encountered a permanent failure.
Use this endpoint to:

- Retry after fixing the root cause (e.g., downstream service recovered)
- Correct bad data and reprocess
- Manually trigger reprocessing via admin tools

## Reset Behavior

When a job is requeued:

- Status transitions from `DEAD_LETTERED` → `AVAILABLE`
- Attempt count resets to 0
- All execution history is preserved (for audit trail)
- Error codes/messages are cleared
- Job becomes immediately available for worker pickup

## Restrictions

- Only `DEAD_LETTERED` jobs can be requeued
- Payload is NOT modified (send as-is)
- Original job ID is preserved
    """,
    response_description="Job successfully requeued with reset attempt count",
)
def requeue_dead_lettered_job(job_id: str, db: Session = Depends(get_db)) -> DlqRequeueResponse:
    """Requeue a dead-lettered job using the same payload and job identity.

    This keeps V1 requeue behavior simple and operationally safe:
    - only DEAD_LETTERED jobs are requeueable
    - payload is not edited here
    - attempt_count resets and the job is made immediately AVAILABLE
    """

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id")

    job = db.query(Job).filter(
        Job.job_id == job_uuid).with_for_update().one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found")

    if job.status != JobStatus.DEAD_LETTERED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="job is not dead-lettered",
        )

    now = datetime.now(timezone.utc)
    job.status = JobStatus.AVAILABLE
    job.run_at = now
    job.attempt_count = 0
    job.lease_owner = None
    job.lease_expires_at = None
    job.completed_at = None
    job.dlq_reason = None
    job.last_error_code = None
    job.last_error_message = None
    db.add(job)
    db.commit()
    db.refresh(job)
    refresh_queue_metrics(db, job.queue_name)

    return DlqRequeueResponse(
        jobId=str(job.job_id),
        status=job.status.value,
        runAt=job.run_at,
        attemptCount=job.attempt_count,
    )
