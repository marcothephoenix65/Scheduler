"""Request/response schemas for job scheduler API."""

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class EnqueueJobRequest(BaseModel):
    """Request to enqueue a new job for asynchronous processing.

    All fields use camelCase aliases in JSON. Timestamps must be ISO 8601 UTC format.
    """

    queue_name: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="queueName",
        description="Name of the queue to enqueue job to. Used for worker filtering and routing."
    )
    job_type: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="jobType",
        description="Type/category of the job (e.g., 'send_email', 'process_image'). Used by workers to select handlers."
    )
    payload: dict[str, Any] = Field(
        ...,
        description="Job-specific data as a JSON object. Passed to worker for processing."
    )
    run_at: Optional[datetime] = Field(
        None,
        alias="runAt",
        description="When to schedule job execution. If omitted or in the past, job runs immediately. ISO 8601 format."
    )
    priority: int = Field(
        0,
        ge=-2147483648,
        le=2147483647,
        description="Priority level for processing order. Higher values processed first. Default 0."
    )
    max_attempts: int = Field(
        ...,
        ge=1,
        alias="maxAttempts",
        description="Maximum retry attempts before dead-lettering. Must be >= 1."
    )
    idempotency_key: Optional[str] = Field(
        None,
        max_length=255,
        alias="idempotencyKey",
        description="Optional idempotency key. If provided, duplicate requests with same key+payload are deduplicated."
    )

    model_config = {"populate_by_name": True}


class EnqueueJobResponse(BaseModel):
    """Response after enqueuing a job."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier (UUID).")
    status: str = Field(...,
                        description="Current job status (PENDING, AVAILABLE, or LEASED).")
    run_at: datetime = Field(..., alias="runAt",
                             description="When the job will run (ISO 8601 UTC).")
    deduplicated: bool = Field(
        ...,
        description="True if this was a duplicate request (same idempotency key+payload) returning existing job."
    )

    model_config = {"populate_by_name": True}


class ConflictErrorResponse(BaseModel):
    """Error response for idempotency conflicts."""

    detail: str = Field(..., description="Error description.")
    error_code: str = Field(
        "IDEMPOTENCY_CONFLICT",
        alias="errorCode",
        description="Machine-readable error code."
    )
    idempotency_key: str = Field(..., alias="idempotencyKey",
                                 description="The conflicting idempotency key.")

    model_config = {"populate_by_name": True}


class ClaimedJobInfo(BaseModel):
    """Details of a job claimed by a worker."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier.")
    queue_name: str = Field(..., alias="queueName",
                            description="Queue name this job was enqueued to.")
    job_type: str = Field(..., alias="jobType",
                          description="Job type/category.")
    payload: dict[str, Any] = Field(...,
                                    description="Job payload from original enqueue request.")
    attempt_number: int = Field(
        ...,
        alias="attemptNumber",
        description="Current attempt number (1-based). Incremented each time job is claimed."
    )
    max_attempts: int = Field(..., alias="maxAttempts",
                              description="Maximum allowed attempts.")
    lease_expires_at: datetime = Field(
        ...,
        alias="leaseExpiresAt",
        description="When this lease expires (ISO 8601 UTC). Must heartbeat before this time."
    )

    model_config = {"populate_by_name": True}


class WorkerClaimRequest(BaseModel):
    """Request to claim jobs for processing."""

    worker_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="workerId",
        description="Unique identifier for this worker (e.g., hostname, pod ID)."
    )
    queue_names: list[str] = Field(
        ...,
        alias="queueNames",
        description="List of queue names to claim jobs from. Jobs claimed in order of priority."
    )
    limit: int = Field(
        2,
        ge=-1,
        le=2147483647,
        description="Max jobs to claim in one call. Use 0 for unlimited (claim all available). Default 2."
    )

    model_config = {"populate_by_name": True}


class WorkerClaimResponse(BaseModel):
    """Response containing jobs claimed for processing."""

    claimed_jobs: list[ClaimedJobInfo] = Field(
        ...,
        alias="claimedJobs",
        description="List of successfully claimed jobs."
    )
    total_claimed: int = Field(
        ...,
        alias="totalClaimed",
        description="Number of jobs claimed (length of claimedJobs array)."
    )

    model_config = {"populate_by_name": True}


class HeartbeatRequest(BaseModel):
    """Request to extend a job lease (prove worker is still processing)."""

    worker_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="workerId",
        description="Worker ID that claimed this job. Must match original claim."
    )
    extend_by_seconds: int | None = Field(
        None,
        ge=1,
        alias="extendBySeconds",
        description="Seconds to extend lease by. If omitted, uses server default (LEASE_DURATION_SECONDS)."
    )

    model_config = {"populate_by_name": True}


class HeartbeatResponse(BaseModel):
    """Response after successful heartbeat."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    lease_expires_at: datetime = Field(
        ...,
        alias="leaseExpiresAt",
        description="New lease expiration time (ISO 8601 UTC)."
    )

    model_config = {"populate_by_name": True}


class SuccessRequest(BaseModel):
    """Request to report successful job completion."""

    worker_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="workerId",
        description="Worker ID that processed this job."
    )
    result_metadata: dict[str, Any] | None = Field(
        None,
        alias="resultMetadata",
        description="Optional metadata about successful result (e.g., computed value, output ID)."
    )

    model_config = {"populate_by_name": True}


class SuccessResponse(BaseModel):
    """Response after reporting successful completion."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(..., description="New status (always SUCCEEDED).")
    completed_at: datetime = Field(
        ...,
        alias="completedAt",
        description="Timestamp when job was marked completed (ISO 8601 UTC)."
    )

    model_config = {"populate_by_name": True}


class FailureRequest(BaseModel):
    """Request to report job processing failure."""

    worker_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        alias="workerId",
        description="Worker ID that processed this job."
    )
    failure_type: str = Field(
        ...,
        alias="failureType",
        description="Type of failure: TRANSIENT (retry) or PERMANENT (dead-letter). Determines routing."
    )
    error_code: str | None = Field(
        None,
        alias="errorCode",
        description="Machine-readable error code (e.g., TIMEOUT, VALIDATION_ERROR, DATABASE_ERROR)."
    )
    error_message: str | None = Field(
        None,
        alias="errorMessage",
        description="Human-readable error description for debugging."
    )

    model_config = {"populate_by_name": True}


class FailureResponse(BaseModel):
    """Response after reporting failure."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(
        ...,
        description="New status: RETRY_WAIT (if transient) or DEAD_LETTERED (if permanent/max attempts)."
    )
    attempt_count: int = Field(
        ...,
        alias="attemptCount",
        description="Attempt count after this failure."
    )
    next_run_at: datetime | None = Field(
        None,
        alias="nextRunAt",
        description="When job will retry (if transient). Null if dead-lettered."
    )

    model_config = {"populate_by_name": True}


class DlqRequeueResponse(BaseModel):
    """Response after requeuing a dead-lettered job."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(..., description="New status (always AVAILABLE).")
    run_at: datetime = Field(
        ...,
        alias="runAt",
        description="When job will run (immediately, ISO 8601 UTC)."
    )
    attempt_count: int = Field(
        ...,
        alias="attemptCount",
        description="Attempt count after requeue (reset to 0)."
    )

    model_config = {"populate_by_name": True}


# Admin/Inspection endpoint schemas

class JobExecutionHistoryDetail(BaseModel):
    """Execution history record for a single job attempt."""

    attempt_number: int = Field(
        ...,
        alias="attemptNumber",
        description="Attempt number (1-based)."
    )
    worker_id: str | None = Field(
        None,
        alias="workerId",
        description="Worker ID that processed this attempt."
    )
    result_status: str | None = Field(
        None,
        alias="resultStatus",
        description="Result: SUCCEEDED, RETRY_WAIT, or DEAD_LETTERED."
    )
    error_code: str | None = Field(
        None,
        alias="errorCode",
        description="Error code if failed."
    )
    error_message: str | None = Field(
        None,
        alias="errorMessage",
        description="Error message if failed."
    )
    finished_at: datetime | None = Field(
        None,
        alias="finishedAt",
        description="When attempt completed (ISO 8601 UTC)."
    )

    model_config = {"populate_by_name": True}


class JobDetailResponse(BaseModel):
    """Detailed information about a specific job including full execution history."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier (UUID).")
    queue_name: str = Field(..., alias="queueName", description="Queue name.")
    job_type: str = Field(..., alias="jobType", description="Job type.")
    status: str = Field(..., description="Current job status.")
    payload: dict[str, Any] = Field(..., description="Original job payload.")
    priority: int = Field(..., description="Priority level.")
    attempt_count: int = Field(
        ...,
        alias="attemptCount",
        description="Number of times job has been claimed/processed."
    )
    max_attempts: int = Field(..., alias="maxAttempts",
                              description="Maximum allowed attempts.")
    run_at: datetime = Field(..., alias="runAt",
                             description="When job runs/ran (ISO 8601 UTC).")
    created_at: datetime = Field(..., alias="createdAt",
                                 description="When job was enqueued (ISO 8601 UTC).")
    completed_at: datetime | None = Field(
        None,
        alias="completedAt",
        description="When job completed (if succeeded). ISO 8601 UTC."
    )
    last_error_code: str | None = Field(
        None,
        alias="lastErrorCode",
        description="Error code from last failure."
    )
    last_error_message: str | None = Field(
        None,
        alias="lastErrorMessage",
        description="Error message from last failure."
    )
    dlq_reason: str | None = Field(
        None,
        alias="dlqReason",
        description="Reason job was dead-lettered (if applicable)."
    )
    idempotency_key: str | None = Field(
        None,
        alias="idempotencyKey",
        description="Idempotency key if job was enqueued with one."
    )
    execution_history: list[JobExecutionHistoryDetail] = Field(
        ...,
        alias="executionHistory",
        description="All attempts and their outcomes."
    )

    model_config = {"populate_by_name": True}


class ListJobsResponse(BaseModel):
    """Response for listing jobs with optional filtering."""

    jobs: list[dict[str, Any]] = Field(
        ...,
        description="Array of job summaries matching the filter criteria."
    )
    total: int = Field(
        ...,
        description="Total number of jobs matching filters (for pagination)."
    )
    limit: int = Field(
        ...,
        description="Limit parameter from request (max results per page)."
    )
    offset: int = Field(
        ...,
        description="Offset parameter from request (pagination position)."
    )

    model_config = {"populate_by_name": True}


class DLQListResponse(BaseModel):
    """Response for listing dead-lettered jobs."""

    jobs: list[dict[str, Any]] = Field(
        ...,
        description="Array of dead-lettered job summaries."
    )
    total: int = Field(
        ...,
        description="Total number of dead-lettered jobs."
    )
    limit: int = Field(..., description="Limit parameter from request.")
    offset: int = Field(..., description="Offset parameter from request.")

    model_config = {"populate_by_name": True}


class QueueMetricsResponse(BaseModel):
    """Queue-level metrics snapshot."""

    queue_name: str = Field(..., alias="queueName", description="Queue name.")
    total_jobs: int = Field(
        ...,
        alias="totalJobs",
        description="Total jobs ever created in this queue."
    )
    available_count: int = Field(
        ...,
        alias="availableJobs",
        description="Jobs in AVAILABLE status (ready to claim)."
    )
    pending_jobs: int = Field(
        ...,
        alias="pendingJobs",
        description="Jobs in PENDING status (scheduled for future)."
    )
    leased_jobs: int = Field(
        ...,
        alias="leasedJobs",
        description="Jobs in LEASED status (currently processing)."
    )
    succeeded_jobs: int = Field(
        ...,
        alias="succeededJobs",
        description="Jobs in SUCCEEDED status (completed successfully)."
    )
    retry_wait_jobs: int = Field(
        ...,
        alias="retryWaitJobs",
        description="Jobs in RETRY_WAIT status (waiting for retry)."
    )
    dead_lettered_jobs: int = Field(
        ...,
        alias="deadLetteredJobs",
        description="Jobs in DEAD_LETTERED status (failed permanently)."
    )
    oldest_available_age_seconds: int | None = Field(
        None,
        alias="oldestAvailableAgeSeconds",
        description="Age in seconds of oldest unclaimed job in this queue. Null if queue empty."
    )

    model_config = {"populate_by_name": True}


class DLQListResponse(BaseModel):
    """Response for listing dead-lettered jobs."""

    jobs: list[dict[str, Any]] = Field(
        ...,
        description="Array of dead-lettered job summaries."
    )
    total: int = Field(
        ...,
        description="Total number of dead-lettered jobs."
    )
    limit: int = Field(..., description="Limit parameter from request.")
    offset: int = Field(..., description="Offset parameter from request.")

    model_config = {"populate_by_name": True}
