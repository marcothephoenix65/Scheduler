from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.schemas import (
    EnqueueJobRequest,
    EnqueueJobResponse,
    ConflictErrorResponse,
)
from app.core.idempotency import compute_request_hash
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
    responses={409: {"model": ConflictErrorResponse}},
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
                return EnqueueJobResponse(
                    jobId=str(existing.job_id),
                    status=existing.status.value,
                    runAt=existing.run_at,
                    deduplicated=True,
                )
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
                return EnqueueJobResponse(
                    jobId=str(existing.job_id),
                    status=existing.status.value,
                    runAt=existing.run_at,
                    deduplicated=True,
                )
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
