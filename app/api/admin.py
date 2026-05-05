"""Admin/inspection endpoints for job details, listing, and metrics."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.metrics import refresh_queue_metrics
from app.db import SessionLocal
from app.models import Job, JobStatus, JobExecutionHistory
from app.schemas import (
    DLQListResponse,
    JobDetailResponse,
    JobExecutionHistoryDetail,
    ListJobsResponse,
    QueueMetricsResponse,
    DlqRequeueResponse,
)
import uuid as _uuid

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/jobs/{job_id}", response_model=JobDetailResponse)
def get_job_detail(job_id: str, db: Session = Depends(get_db)) -> JobDetailResponse:
    """Get detailed information about a specific job.

    Includes job metadata, current status, execution history, and error details.
    """

    job_id = job_id.strip()
    if not job_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found")

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id")

    job = db.query(Job).filter_by(job_id=job_uuid).one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found")

    # Get execution history
    execution_history = (
        db.query(JobExecutionHistory)
        .filter_by(job_id=job_uuid)
        .order_by(JobExecutionHistory.attempt_number)
        .all()
    )

    history_detail = [
        JobExecutionHistoryDetail(
            attempt_number=eh.attempt_number,
            worker_id=eh.worker_id,
            result_status=eh.result_status,
            error_code=eh.error_code,
            error_message=eh.error_message,
            finished_at=eh.finished_at,
        )
        for eh in execution_history
    ]

    return JobDetailResponse(
        jobId=str(job.job_id),
        queueName=job.queue_name,
        jobType=job.job_type,
        status=job.status.value,
        payload=job.payload_json,
        priority=job.priority,
        attemptCount=job.attempt_count,
        maxAttempts=job.max_attempts,
        runAt=job.run_at,
        createdAt=job.created_at,
        completedAt=job.completed_at,
        lastErrorCode=job.last_error_code,
        lastErrorMessage=job.last_error_message,
        dlqReason=job.dlq_reason,
        idempotencyKey=job.idempotency_key,
        executionHistory=history_detail,
    )


@router.get("/jobs", response_model=ListJobsResponse)
def list_jobs(
    queue_name: str | None = Query(None, alias="queueName"),
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(100, ge=1, le=2147483647),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> ListJobsResponse:
    """List jobs with optional filtering by queue and status.

    Query Parameters:
    - queueName: optional filter by queue name
    - status: optional filter by job status (PENDING, AVAILABLE, LEASED, SUCCEEDED, RETRY_WAIT, DEAD_LETTERED)
    - limit: max results (1-1000, default 100)
    - offset: pagination offset (default 0)
    """

    query = db.query(Job)

    if queue_name:
        query = query.filter_by(queue_name=queue_name)

    if status_filter:
        try:
            status_enum = JobStatus[status_filter.upper()]
            query = query.filter_by(status=status_enum)
        except KeyError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"invalid status: {status_filter}")

    total = query.count()

    jobs = (
        query
        .order_by(Job.created_at.desc())
        .limit(limit)
        .offset(offset)
        .all()
    )

    jobs_data = [
        {
            "jobId": str(j.job_id),
            "queueName": j.queue_name,
            "jobType": j.job_type,
            "status": j.status.value,
            "attemptCount": j.attempt_count,
            "maxAttempts": j.max_attempts,
            "runAt": j.run_at,
            "createdAt": j.created_at,
            "completedAt": j.completed_at,
        }
        for j in jobs
    ]

    return ListJobsResponse(
        jobs=jobs_data,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/dlq", response_model=DLQListResponse)
def list_dlq_jobs(
    limit: int = Query(100, ge=0, le=2147483647),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> DLQListResponse:
    """List all dead-lettered jobs.

    Query Parameters:
    - limit: max results (1-1000, default 100)
    - offset: pagination offset (default 0)
    """

    query = db.query(Job).filter_by(status=JobStatus.DEAD_LETTERED)
    total = query.count()

    jobs = (
        query
        .order_by(Job.created_at.desc())
        .limit(limit)
        .offset(offset)
        .all()
    )

    jobs_data = [
        {
            "jobId": str(j.job_id),
            "queueName": j.queue_name,
            "jobType": j.job_type,
            "attemptCount": j.attempt_count,
            "maxAttempts": j.max_attempts,
            "dlqReason": j.dlq_reason,
            "createdAt": j.created_at,
            "completedAt": j.completed_at,
            "lastErrorCode": j.last_error_code,
        }
        for j in jobs
    ]

    return DLQListResponse(
        jobs=jobs_data,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/queues/{queue_name}/metrics", response_model=QueueMetricsResponse)
def get_queue_metrics(
    queue_name: str, db: Session = Depends(get_db)
) -> QueueMetricsResponse:
    """Get metrics for a specific queue.

    Includes job counts by status, oldest available job age, etc.
    """

    now = datetime.now(timezone.utc)

    counts = {status.value: 0 for status in JobStatus}
    rows = (
        db.query(Job.status, func.count(Job.job_id))
        .filter(Job.queue_name == queue_name)
        .group_by(Job.status)
        .all()
    )
    for status, count in rows:
        counts[status.value] = int(count)

    total = sum(counts.values())
    oldest_available = (
        db.query(Job.created_at)
        .filter_by(queue_name=queue_name, status=JobStatus.AVAILABLE)
        .order_by(Job.created_at)
        .first()
    )

    oldest_age_seconds = None
    if oldest_available:
        age = now - oldest_available[0]
        oldest_age_seconds = int(age.total_seconds())

    refresh_queue_metrics(db, queue_name)

    return QueueMetricsResponse(
        queue_name=queue_name,
        total_jobs=total,
        available_count=counts[JobStatus.AVAILABLE.value],
        pending_jobs=counts[JobStatus.PENDING.value],
        leased_jobs=counts[JobStatus.LEASED.value],
        succeeded_jobs=counts[JobStatus.SUCCEEDED.value],
        retry_wait_jobs=counts[JobStatus.RETRY_WAIT.value],
        dead_lettered_jobs=counts[JobStatus.DEAD_LETTERED.value],
        oldest_available_age_seconds=oldest_age_seconds,
    )


@router.post("/dlq/jobs/{job_id}/requeue", response_model=DlqRequeueResponse)
def requeue_dlq_job(job_id: str, db: Session = Depends(get_db)):
    """Requeue a dead-lettered job for processing.

    Restores the job to AVAILABLE status and resets attempt_count to 0,
    allowing it to be claimed and processed again by workers.
    Only dead-lettered jobs can be requeued.
    """

    try:
        job_uuid = _uuid.UUID(job_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid job id")

    stmt = select(Job).where(Job.job_id == job_uuid).with_for_update()
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="job not found")

    if job.status != JobStatus.DEAD_LETTERED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="job is not dead-lettered")

    # Reset the job to AVAILABLE state for reprocessing
    job.status = JobStatus.AVAILABLE
    job.attempt_count = 0
    job.completed_at = None
    job.dlq_reason = None
    job.lease_owner = None
    job.lease_expires_at = None
    db.add(job)
    db.commit()
    refresh_queue_metrics(db, job.queue_name)

    return DlqRequeueResponse(
        jobId=str(job.job_id),
        status=job.status.value,
        runAt=job.run_at,
        attemptCount=job.attempt_count,
    )
