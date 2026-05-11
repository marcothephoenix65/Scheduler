from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Job, JobExecutionHistory, JobStatus


class InvalidTransition(Exception):
    pass


class LeaseError(Exception):
    pass


def determine_initial_status(
    run_at: datetime,
    now: Optional[datetime] = None,
) -> JobStatus:
    """Determine initial job status based on run_at timestamp.

    If run_at is in the past or present, the job is immediately available
    for claiming. Otherwise, it waits in PENDING state until the time arrives.

    Args:
        run_at: The time the job should become available.
        now: Optional reference time, primarily for deterministic tests.

    Returns:
        JobStatus.AVAILABLE if run_at <= now, else JobStatus.PENDING
    """
    now = now or datetime.now(timezone.utc)
    return JobStatus.AVAILABLE if run_at <= now else JobStatus.PENDING


def transition_job_state(
    session: Session,
    job_id: uuid.UUID,
    new_state: JobStatus,
    expected_state: Optional[JobStatus] = None,
    lease_owner: Optional[str] = None,
    lease_expires_at: Optional[datetime] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    dlq_reason: Optional[str] = None,
):
    """Atomically transition a job to `new_state`.

    - Locks the job row FOR UPDATE.
    - Optionally checks `expected_state` before applying the transition.
    - Verifies `lease_owner` when transitioning out of `LEASED` where appropriate.
    - Updates lease fields, attempt count, and writes a basic execution history entry
      for `LEASED` transitions.

    This function intentionally keeps behavior minimal; callers and endpoints
    implement richer semantics (retry schedule, heartbeat rules, etc.).

    The helper only flushes its changes. Callers own the transaction and must
    commit once they have finished any related writes.
    """
    if not isinstance(job_id, uuid.UUID):
        raise TypeError("job_id must be a UUID")

    now = datetime.now(timezone.utc)

    stmt = select(Job).where(Job.job_id == job_id).with_for_update()
    job = session.execute(stmt).scalar_one_or_none()
    if job is None:
        raise ValueError(f"job not found: {job_id}")

    # validate expected state when provided
    if expected_state is not None and job.status != expected_state:
        raise InvalidTransition(
            f"expected {expected_state}, current {job.status}"
        )

    # If a job is currently leased, only allow a different owner to take it over
    # when the lease has actually expired and the caller is reclaiming it.
    if job.status == JobStatus.LEASED and lease_owner is not None:
        lease_is_expired = job.lease_expires_at is not None and job.lease_expires_at < now
        if not (new_state == JobStatus.LEASED and lease_is_expired):
            if job.lease_owner != lease_owner:
                raise LeaseError("caller is not current lease owner")

    if new_state == JobStatus.LEASED:
        if lease_owner is None:
            raise ValueError("lease_owner is required when leasing a job")
        if lease_expires_at is None:
            raise ValueError(
                "lease_expires_at is required when leasing a job")

    # perform the transition
    prev_state = job.status
    job.status = new_state

    # clear or set lease fields depending on new state
    if new_state == JobStatus.SUCCEEDED:
        job.lease_owner = None
        job.lease_expires_at = None
        job.completed_at = now

    elif new_state == JobStatus.LEASED:
        job.lease_owner = lease_owner
        job.lease_expires_at = lease_expires_at
        # increment attempt_count when claiming
        job.attempt_count = (job.attempt_count or 0) + 1
        # create a new execution history record for this lease
        eh = JobExecutionHistory(
            job_id=job.job_id,
            attempt_number=job.attempt_count,
            worker_id=lease_owner or "",
            leased_at=now,
            lease_expired_at=lease_expires_at,
            heartbeat_count=0,
            started_at=now,
        )
        session.add(eh)

    elif new_state == JobStatus.RETRY_WAIT:
        job.lease_owner = None
        job.lease_expires_at = None
        job.last_error_code = error_code
        job.last_error_message = error_message

    elif new_state == JobStatus.DEAD_LETTERED:
        job.lease_owner = None
        job.lease_expires_at = None
        job.dlq_reason = dlq_reason
        job.completed_at = now

    else:
        # generic safety: if leaving LEASED clear lease fields
        if prev_state == JobStatus.LEASED and new_state != JobStatus.LEASED:
            job.lease_owner = None
            job.lease_expires_at = None

    session.add(job)
    session.flush()

    return job
