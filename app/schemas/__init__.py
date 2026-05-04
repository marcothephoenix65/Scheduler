"""Request/response schemas for job scheduler API."""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class EnqueueJobRequest(BaseModel):
    """Request to enqueue a new job."""

    queue_name: str = Field(..., min_length=1,
                            max_length=128, alias="queueName")
    job_type: str = Field(..., min_length=1, max_length=128, alias="jobType")
    payload: dict[str, Any] = Field(...)
    run_at: Optional[datetime] = Field(None, alias="runAt")
    priority: int = Field(0, ge=-2147483648, le=2147483647)
    max_attempts: int = Field(..., ge=1, alias="maxAttempts")
    idempotency_key: Optional[str] = Field(
        None, max_length=255, alias="idempotencyKey")

    model_config = {"populate_by_name": True}


class EnqueueJobResponse(BaseModel):
    """Response after enqueuing a job."""

    job_id: str = Field(..., alias="jobId")
    status: str
    run_at: datetime = Field(..., alias="runAt")
    deduplicated: bool

    model_config = {"populate_by_name": True}


class ConflictErrorResponse(BaseModel):
    """Error response for idempotency conflicts."""

    detail: str
    error_code: str = Field("IDEMPOTENCY_CONFLICT", alias="errorCode")
    idempotency_key: str = Field(..., alias="idempotencyKey")

    model_config = {"populate_by_name": True}


class ClaimedJobInfo(BaseModel):
    """Details of a job claimed by a worker."""

    job_id: str = Field(..., alias="jobId")
    queue_name: str = Field(..., alias="queueName")
    job_type: str = Field(..., alias="jobType")
    payload: dict[str, Any]
    attempt_number: int = Field(..., alias="attemptNumber")
    max_attempts: int = Field(..., alias="maxAttempts")
    lease_token: str = Field(..., alias="leaseToken")
    lease_expires_at: datetime = Field(..., alias="leaseExpiresAt")

    model_config = {"populate_by_name": True}


class WorkerClaimRequest(BaseModel):
    """Request to claim jobs for processing."""

    worker_id: str = Field(..., min_length=1, max_length=128, alias="workerId")
    queue_names: list[str] = Field(..., min_length=1, alias="queueNames")
    limit: int = Field(2, ge=1, le=100)

    model_config = {"populate_by_name": True}


class WorkerClaimResponse(BaseModel):
    """Response containing claimed jobs."""

    claimed_jobs: list[ClaimedJobInfo] = Field(..., alias="claimedJobs")
    total_claimed: int = Field(..., alias="totalClaimed")

    model_config = {"populate_by_name": True}


class HeartbeatRequest(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=128, alias="workerId")
    extend_by_seconds: int | None = Field(None, ge=1, alias="extendBySeconds")

    model_config = {"populate_by_name": True}


class HeartbeatResponse(BaseModel):
    job_id: str = Field(..., alias="jobId")
    lease_expires_at: datetime = Field(..., alias="leaseExpiresAt")

    model_config = {"populate_by_name": True}


class SuccessRequest(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=128, alias="workerId")
    result_metadata: dict[str, Any] | None = Field(
        None, alias="resultMetadata")

    model_config = {"populate_by_name": True}


class SuccessResponse(BaseModel):
    job_id: str = Field(..., alias="jobId")
    status: str
    completed_at: datetime = Field(..., alias="completedAt")

    model_config = {"populate_by_name": True}


class FailureRequest(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=128, alias="workerId")
    failure_type: str = Field(..., alias="failureType")
    error_code: str | None = Field(None, alias="errorCode")
    error_message: str | None = Field(None, alias="errorMessage")

    model_config = {"populate_by_name": True}


class FailureResponse(BaseModel):
    job_id: str = Field(..., alias="jobId")
    status: str
    attempt_count: int = Field(..., alias="attemptCount")
    next_run_at: datetime | None = Field(None, alias="nextRunAt")

    model_config = {"populate_by_name": True}


class DlqRequeueResponse(BaseModel):
    job_id: str = Field(..., alias="jobId")
    status: str
    run_at: datetime = Field(..., alias="runAt")
    attempt_count: int = Field(..., alias="attemptCount")

    model_config = {"populate_by_name": True}


# Admin/Inspection endpoint schemas

class JobExecutionHistoryDetail(BaseModel):
    """Execution history record for a job."""

    attempt_number: int = Field(..., alias="attemptNumber")
    worker_id: str | None = Field(None, alias="workerId")
    result_status: str | None = Field(None, alias="resultStatus")
    error_code: str | None = Field(None, alias="errorCode")
    error_message: str | None = Field(None, alias="errorMessage")
    finished_at: datetime | None = Field(None, alias="finishedAt")

    model_config = {"populate_by_name": True}


class JobDetailResponse(BaseModel):
    """Detailed information about a specific job."""

    job_id: str = Field(..., alias="jobId")
    queue_name: str = Field(..., alias="queueName")
    job_type: str = Field(..., alias="jobType")
    status: str
    payload: dict[str, Any]
    priority: int
    attempt_count: int = Field(..., alias="attemptCount")
    max_attempts: int = Field(..., alias="maxAttempts")
    run_at: datetime = Field(..., alias="runAt")
    created_at: datetime = Field(..., alias="createdAt")
    completed_at: datetime | None = Field(None, alias="completedAt")
    last_error_code: str | None = Field(None, alias="lastErrorCode")
    last_error_message: str | None = Field(None, alias="lastErrorMessage")
    dlq_reason: str | None = Field(None, alias="dlqReason")
    idempotency_key: str | None = Field(None, alias="idempotencyKey")
    execution_history: list[JobExecutionHistoryDetail] = Field(
        ..., alias="executionHistory")

    model_config = {"populate_by_name": True}


class ListJobsResponse(BaseModel):
    """Response for listing jobs with optional filtering."""

    jobs: list[dict[str, Any]]
    total: int
    limit: int
    offset: int

    model_config = {"populate_by_name": True}


class QueueMetricsResponse(BaseModel):
    """Queue-level metrics."""

    queue_name: str = Field(..., alias="queueName")
    total_jobs: int = Field(..., alias="totalJobs")
    available_jobs: int = Field(..., alias="availableJobs")
    pending_jobs: int = Field(..., alias="pendingJobs")
    leased_jobs: int = Field(..., alias="leasedJobs")
    succeeded_jobs: int = Field(..., alias="succeededJobs")
    retry_wait_jobs: int = Field(..., alias="retryWaitJobs")
    dead_lettered_jobs: int = Field(..., alias="deadLetteredJobs")
    oldest_available_age_seconds: int | None = Field(
        None, alias="oldestAvailableAgeSeconds")

    model_config = {"populate_by_name": True}


class DLQListResponse(BaseModel):
    """Response for listing dead-lettered jobs."""

    jobs: list[dict[str, Any]]
    total: int
    limit: int
    offset: int

    model_config = {"populate_by_name": True}
