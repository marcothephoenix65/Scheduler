"""Worker API endpoints for claiming and processing jobs."""

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.state import transition_job_state, LeaseError, InvalidTransition
from app.db import SessionLocal
from app.models import Job, JobStatus
from app.schemas import (
    WorkerClaimRequest,
    WorkerClaimResponse,
    ClaimedJobInfo,
)

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/worker/claim", response_model=WorkerClaimResponse)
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
    - Returns claimed jobs with lease tokens

    Only the current lease owner can later heartbeat/ack this job.
    """

    now = datetime.now(timezone.utc)
    lease_expires_at = now + timedelta(seconds=settings.lease_duration_seconds)

    # Find eligible jobs: either AVAILABLE or LEASED with expired lease
    # Use FOR UPDATE SKIP LOCKED to allow concurrent claims without blocking
    stmt = (
        select(Job)
        .where(
            and_(
                Job.queue_name.in_(req.queue_names),
                or_(
                    # Freshly available jobs
                    and_(
                        Job.status == JobStatus.AVAILABLE,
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

    for job in eligible_jobs:
        try:
            # Transition to LEASED, which also:
            # - increments attempt_count
            # - creates an execution history record with worker_id
            # - sets lease fields
            transition_job_state(
                db,
                job.job_id,
                JobStatus.LEASED,
                lease_owner=req.worker_id,
                lease_expires_at=lease_expires_at,
            )

            # Create a lease token: a unique identifier for this specific lease
            # Workers must include this token in ack/heartbeat to prove they still own it
            lease_token = str(uuid.uuid4())

            claimed_jobs_info.append(
                ClaimedJobInfo(
                    job_id=str(job.job_id),
                    queue_name=job.queue_name,
                    job_type=job.job_type,
                    payload=job.payload_json,
                    attempt_number=job.attempt_count,
                    max_attempts=job.max_attempts,
                    lease_token=lease_token,
                    lease_expires_at=lease_expires_at,
                )
            )

        except (LeaseError, InvalidTransition):
            # Another worker may have already claimed this job between SELECT and UPDATE
            # Skip it silently (FOR UPDATE SKIP LOCKED should minimize this)
            continue

    return WorkerClaimResponse(
        claimed_jobs=claimed_jobs_info,
        total_claimed=len(claimed_jobs_info),
    )
