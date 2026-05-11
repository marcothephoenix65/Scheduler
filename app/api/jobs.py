from datetime import datetime, timezone
from time import perf_counter

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.schemas import (
    EnqueueJobRequest,
    EnqueueJobResponse,
    ConflictErrorResponse,
    ErrorResponse,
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
            "description": "Idempotency key conflict: same key with different payload",
        },
        500: {
            "model": ErrorResponse,
            "description": "Unexpected database integrity error",
        },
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
- `422`: Invalid request body or parameters
- `409`: Idempotency key conflict
- `500`: Internal error (rare)
    """,
    response_description="Job successfully enqueued with unique ID and status",
)
def enqueue_job(
    req: EnqueueJobRequest, db: Session = Depends(get_db)
) -> EnqueueJobResponse:
    """Enqueue a job with optional idempotency protection.

    Behavior follows Phase 4 of the project plan:
    - canonicalize payload and compute a request hash
    - if idempotency key exists and matches an existing job with the same hash,
      return the existing job (deduplicated)
    - if idempotency key exists and hashes differ, return 409
    - otherwise insert a new job (AVAILABLE if run_at <= now, else PENDING)
    """

    started_at = perf_counter()
    now = datetime.now(timezone.utc)
    run_at = req.run_at or now
    request_hash = compute_request_hash(
        req.payload,
        queue_name=req.queue_name,
        job_type=req.job_type,
        run_at=req.run_at,
        priority=req.priority,
        max_attempts=req.max_attempts,
    )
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
                .filter_by(
                    queue_name=req.queue_name, idempotency_key=req.idempotency_key
                )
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
            content={"detail": "Internal server error"},
        )

    return EnqueueJobResponse(
        jobId=str(job.job_id),
        status=job.status.value,
        runAt=job.run_at,
        deduplicated=False,
    )
