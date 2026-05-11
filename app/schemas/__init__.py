"""Request/response schemas for job scheduler API."""

from datetime import datetime
from typing import Any, Annotated, Literal, Optional

from pydantic import BaseModel, Field, field_validator


# Strict queue name pattern to prevent Prometheus metric cardinality explosion.
# Only lowercase letters, numbers, hyphens, underscores. Max 64 chars.
QUEUE_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"
SANE_IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"

QueueNameStr = Annotated[str, Field(
    min_length=1, max_length=64, pattern=QUEUE_NAME_PATTERN)]
WorkerIdStr = Annotated[str, Field(
    min_length=1, max_length=128, pattern=SANE_IDENTIFIER_PATTERN,
    description="Worker identifier (can use uppercase, dots, colons for flexibility).")]
JobTypeStr = Annotated[str, Field(
    min_length=1, max_length=128, pattern=SANE_IDENTIFIER_PATTERN,
    description="Job type identifier (can use uppercase, dots, colons).")]
IdempotencyKeyStr = Annotated[str, Field(
    min_length=1, max_length=255, pattern=SANE_IDENTIFIER_PATTERN,
    description="Idempotency key (can use uppercase, dots, colons).")]


class EnqueueJobRequest(BaseModel):
    """Request to enqueue a new job for asynchronous processing.

    All fields use camelCase aliases in JSON. Timestamps must be ISO 8601 UTC format.
    """

    queue_name: QueueNameStr = Field(
        ..., alias="queueName",
        description="Name of the queue to enqueue job to. Used for worker filtering and routing.",
    )
    job_type: JobTypeStr = Field(
        ..., alias="jobType",
        description="Type/category of the job (e.g., 'send_email', 'process_image'). Used by workers to select handlers.",
    )
    payload: dict[str, Any] = Field(
        ...,
        description="Job-specific data as a JSON object. Passed to worker for processing.",
    )
    run_at: Optional[datetime] = Field(
        None,
        alias="runAt",
        description="When to schedule job execution. If omitted or in the past, job runs immediately. ISO 8601 format.",
    )
    priority: int = Field(
        0,
        ge=-2147483648,
        le=2147483647,
        description="Priority level for processing order. Higher values processed first. Default 0.",
    )
    max_attempts: int = Field(
        ...,
        ge=1,
        alias="maxAttempts",
        description="Maximum retry attempts before dead-lettering. Must be >= 1.",
    )
    idempotency_key: Optional[IdempotencyKeyStr] = Field(
        None,
        alias="idempotencyKey",
        description="Optional idempotency key. If provided, duplicate requests with same key+payload are deduplicated.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "queueName": "emails",
                "jobType": "send_welcome_email",
                "payload": {
                    "userId": "user-123",
                    "to": "user@example.com",
                    "template": "welcome",
                },
                "priority": 10,
                "maxAttempts": 3,
                "idempotencyKey": "welcome-user-123",
            }
        },
    }


class EnqueueJobResponse(BaseModel):
    """Response after enqueuing a job."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier (UUID).")
    status: str = Field(
        ...,
        description=(
            "Current persisted job status. Newly enqueued jobs start as PENDING "
            "or AVAILABLE; deduplicated responses return the existing job's current status."
        ),
    )
    run_at: datetime = Field(
        ..., alias="runAt", description="When the job will run (ISO 8601 UTC)."
    )
    deduplicated: bool = Field(
        ...,
        description="True if this was a duplicate request (same idempotency key+payload) returning existing job.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "status": "AVAILABLE",
                "runAt": "2026-05-01T12:00:00Z",
                "deduplicated": False,
            }
        },
    }


class ConflictErrorResponse(BaseModel):
    """Error response for idempotency conflicts."""

    detail: str = Field(..., description="Error description.")
    error_code: str = Field(
        "IDEMPOTENCY_CONFLICT",
        alias="errorCode",
        description="Machine-readable error code.",
    )
    idempotency_key: str = Field(
        ..., alias="idempotencyKey", description="The conflicting idempotency key."
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "detail": "Idempotency key conflict",
                "errorCode": "IDEMPOTENCY_CONFLICT",
                "idempotencyKey": "welcome-user-123",
            }
        },
    }


class ErrorResponse(BaseModel):
    """Standard error response for request, lookup, and state errors."""

    detail: str = Field(..., description="Human-readable error detail.")

    model_config = {
        "json_schema_extra": {
            "example": {
                "detail": "job not found",
            }
        }
    }


class ClaimedJobInfo(BaseModel):
    """Details of a job claimed by a worker."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier.")
    queue_name: str = Field(
        ..., alias="queueName", description="Queue name this job was enqueued to."
    )
    job_type: str = Field(..., alias="jobType",
                          description="Job type/category.")
    payload: dict[str, Any] = Field(
        ..., description="Job payload from original enqueue request."
    )
    attempt_number: int = Field(
        ...,
        alias="attemptNumber",
        description="Current attempt number (1-based). Incremented each time job is claimed.",
    )
    max_attempts: int = Field(
        ..., alias="maxAttempts", description="Maximum allowed attempts."
    )
    lease_expires_at: datetime = Field(
        ...,
        alias="leaseExpiresAt",
        description="When this lease expires (ISO 8601 UTC). Must heartbeat before this time.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "queueName": "emails",
                "jobType": "send_welcome_email",
                "payload": {
                    "userId": "user-123",
                    "to": "user@example.com",
                },
                "attemptNumber": 1,
                "maxAttempts": 3,
                "leaseExpiresAt": "2026-05-01T12:01:00Z",
            }
        },
    }


class WorkerClaimRequest(BaseModel):
    """Request to claim jobs for processing."""

    worker_id: WorkerIdStr = Field(
        ..., alias="workerId",
        description="Unique identifier for this worker (e.g., hostname, pod ID).",
    )
    queue_names: list[QueueNameStr] = Field(
        ...,
        min_length=1,
        alias="queueNames",
        description="List of queue names to claim jobs from. Jobs claimed in order of priority.",
    )
    limit: int = Field(
        2,
        ge=1,
        le=2147483647,
        description="Max jobs to claim in one call. Claim at most N jobs. Default 2.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "workerId": "worker-email-1",
                "queueNames": ["emails", "webhooks"],
                "limit": 5,
            }
        },
    }

    @field_validator("queue_names")
    @classmethod
    def queue_names_must_be_unique(cls, queue_names: list[str]) -> list[str]:
        if len(set(queue_names)) != len(queue_names):
            raise ValueError("queueNames must not contain duplicates")
        return queue_names


class WorkerClaimResponse(BaseModel):
    """Response containing jobs claimed for processing."""

    claimed_jobs: list[ClaimedJobInfo] = Field(
        ..., alias="claimedJobs", description="List of successfully claimed jobs."
    )
    total_claimed: int = Field(
        ...,
        alias="totalClaimed",
        description="Number of jobs claimed (length of claimedJobs array).",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "claimedJobs": [
                    {
                        "jobId": "550e8400-e29b-41d4-a716-446655440000",
                        "queueName": "emails",
                        "jobType": "send_welcome_email",
                        "payload": {
                            "userId": "user-123",
                            "to": "user@example.com",
                        },
                        "attemptNumber": 1,
                        "maxAttempts": 3,
                        "leaseExpiresAt": "2026-05-01T12:01:00Z",
                    }
                ],
                "totalClaimed": 1,
            }
        },
    }


class HeartbeatRequest(BaseModel):
    """Request to extend a job lease (prove worker is still processing)."""

    worker_id: WorkerIdStr = Field(
        ..., alias="workerId",
        description="Worker ID that claimed this job. Must match original claim.",
    )
    extend_by_seconds: int | None = Field(
        None,
        ge=1,
        alias="extendBySeconds",
        description="Seconds to extend lease by. If omitted, uses server default (LEASE_DURATION_SECONDS).",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "workerId": "worker-email-1",
                "extendBySeconds": 30,
            }
        },
    }


class HeartbeatResponse(BaseModel):
    """Response after successful heartbeat."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    lease_expires_at: datetime = Field(
        ...,
        alias="leaseExpiresAt",
        description="New lease expiration time (ISO 8601 UTC).",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "leaseExpiresAt": "2026-05-01T12:01:30Z",
            }
        },
    }


class SuccessRequest(BaseModel):
    """Request to report successful job completion."""

    worker_id: WorkerIdStr = Field(
        ..., alias="workerId",
        description="Worker ID that processed this job.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "workerId": "worker-email-1",
            }
        },
    }


class SuccessResponse(BaseModel):
    """Response after reporting successful completion."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(..., description="New status (always SUCCEEDED).")
    completed_at: datetime = Field(
        ...,
        alias="completedAt",
        description="Timestamp when job was marked completed (ISO 8601 UTC).",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "status": "SUCCEEDED",
                "completedAt": "2026-05-01T12:00:45Z",
            }
        },
    }


class FailureRequest(BaseModel):
    """Request to report job processing failure."""

    worker_id: WorkerIdStr = Field(
        ..., alias="workerId",
        description="Worker ID that processed this job.",
    )
    failure_type: Literal["TRANSIENT", "PERMANENT"] = Field(
        ...,
        alias="failureType",
        description="Type of failure: TRANSIENT (retry) or PERMANENT (dead-letter). Determines routing.",
    )
    error_code: str | None = Field(
        None,
        alias="errorCode",
        description="Machine-readable error code (e.g., TIMEOUT, VALIDATION_ERROR, DATABASE_ERROR).",
    )
    error_message: str | None = Field(
        None,
        alias="errorMessage",
        description="Human-readable error description for debugging.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "workerId": "worker-email-1",
                "failureType": "TRANSIENT",
                "errorCode": "SMTP_TIMEOUT",
                "errorMessage": "Timed out waiting for provider response",
            }
        },
    }


class FailureResponse(BaseModel):
    """Response after reporting failure."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(
        ...,
        description="New status: RETRY_WAIT (if transient) or DEAD_LETTERED (if permanent/max attempts).",
    )
    attempt_count: int = Field(
        ..., alias="attemptCount", description="Attempt count after this failure."
    )
    next_run_at: datetime | None = Field(
        None,
        alias="nextRunAt",
        description="When job will retry (if transient). Null if dead-lettered.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "status": "RETRY_WAIT",
                "attemptCount": 1,
                "nextRunAt": "2026-05-01T12:02:30Z",
            }
        },
    }


class DlqRequeueResponse(BaseModel):
    """Response after requeuing a dead-lettered job."""

    job_id: str = Field(..., alias="jobId", description="Job ID.")
    status: str = Field(..., description="New status (always AVAILABLE).")
    run_at: datetime = Field(
        ...,
        alias="runAt",
        description=(
            "Retained runAt value for the job. Workers can claim the requeued job once this timestamp is due."
        ),
    )
    attempt_count: int = Field(
        ...,
        alias="attemptCount",
        description="Attempt count after requeue (reset to 0).",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "status": "AVAILABLE",
                "runAt": "2026-05-01T12:00:00Z",
                "attemptCount": 0,
            }
        },
    }


# Admin/Inspection endpoint schemas


class JobExecutionHistoryDetail(BaseModel):
    """Execution history record for a single job attempt."""

    attempt_number: int = Field(
        ..., alias="attemptNumber", description="Attempt number (1-based)."
    )
    worker_id: str | None = Field(
        None, alias="workerId", description="Worker ID that processed this attempt."
    )
    result_status: str | None = Field(
        None,
        alias="resultStatus",
        description="Result: SUCCEEDED, RETRY_WAIT, or DEAD_LETTERED.",
    )
    error_code: str | None = Field(
        None, alias="errorCode", description="Error code if failed."
    )
    error_message: str | None = Field(
        None, alias="errorMessage", description="Error message if failed."
    )
    finished_at: datetime | None = Field(
        None, alias="finishedAt", description="When attempt completed (ISO 8601 UTC)."
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "attemptNumber": 1,
                "workerId": "worker-email-1",
                "resultStatus": "SUCCEEDED",
                "errorCode": None,
                "errorMessage": None,
                "finishedAt": "2026-05-01T12:00:45Z",
            }
        },
    }


class JobDetailResponse(BaseModel):
    """Detailed information about a specific job including attempt outcome history."""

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
        description="Number of times job has been claimed/processed.",
    )
    max_attempts: int = Field(
        ..., alias="maxAttempts", description="Maximum allowed attempts."
    )
    run_at: datetime = Field(
        ..., alias="runAt", description="When job runs/ran (ISO 8601 UTC)."
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="When job was enqueued (ISO 8601 UTC)."
    )
    completed_at: datetime | None = Field(
        None,
        alias="completedAt",
        description="When job completed (if succeeded). ISO 8601 UTC.",
    )
    last_error_code: str | None = Field(
        None, alias="lastErrorCode", description="Error code from last failure."
    )
    last_error_message: str | None = Field(
        None, alias="lastErrorMessage", description="Error message from last failure."
    )
    dlq_reason: str | None = Field(
        None,
        alias="dlqReason",
        description="Reason job was dead-lettered (if applicable).",
    )
    idempotency_key: str | None = Field(
        None,
        alias="idempotencyKey",
        description="Idempotency key if job was enqueued with one.",
    )
    execution_history: list[JobExecutionHistoryDetail] = Field(
        ..., alias="executionHistory", description="All attempts and their outcomes."
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "queueName": "emails",
                "jobType": "send_welcome_email",
                "status": "SUCCEEDED",
                "payload": {
                    "userId": "user-123",
                    "to": "user@example.com",
                },
                "priority": 10,
                "attemptCount": 1,
                "maxAttempts": 3,
                "runAt": "2026-05-01T12:00:00Z",
                "createdAt": "2026-05-01T12:00:00Z",
                "completedAt": "2026-05-01T12:00:45Z",
                "lastErrorCode": None,
                "lastErrorMessage": None,
                "dlqReason": None,
                "idempotencyKey": "welcome-user-123",
                "executionHistory": [
                    {
                        "attemptNumber": 1,
                        "workerId": "worker-email-1",
                        "resultStatus": "SUCCEEDED",
                        "errorCode": None,
                        "errorMessage": None,
                        "finishedAt": "2026-05-01T12:00:45Z",
                    }
                ],
            }
        },
    }


class JobSummary(BaseModel):
    """Compact job representation returned from the list endpoint."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier.")
    queue_name: str = Field(..., alias="queueName", description="Queue name.")
    job_type: str = Field(..., alias="jobType", description="Job type.")
    status: str = Field(..., description="Current job status.")
    attempt_count: int = Field(
        ..., alias="attemptCount", description="Current attempt count."
    )
    max_attempts: int = Field(
        ..., alias="maxAttempts", description="Maximum allowed attempts."
    )
    run_at: datetime = Field(
        ..., alias="runAt", description="When job is eligible to run."
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="When job was created."
    )
    completed_at: datetime | None = Field(
        None,
        alias="completedAt",
        description="When job reached a terminal state, if applicable.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "queueName": "emails",
                "jobType": "send_welcome_email",
                "status": "AVAILABLE",
                "attemptCount": 0,
                "maxAttempts": 3,
                "runAt": "2026-05-01T12:00:00Z",
                "createdAt": "2026-05-01T12:00:00Z",
                "completedAt": None,
            }
        },
    }


class DLQJobSummary(BaseModel):
    """Compact dead-lettered job representation returned from the DLQ endpoint."""

    job_id: str = Field(..., alias="jobId",
                        description="Unique job identifier.")
    queue_name: str = Field(..., alias="queueName", description="Queue name.")
    job_type: str = Field(..., alias="jobType", description="Job type.")
    attempt_count: int = Field(
        ..., alias="attemptCount", description="Final attempt count."
    )
    max_attempts: int = Field(
        ..., alias="maxAttempts", description="Maximum allowed attempts."
    )
    dlq_reason: str | None = Field(
        None,
        alias="dlqReason",
        description="Reason the job entered the dead-letter queue.",
    )
    created_at: datetime = Field(
        ..., alias="createdAt", description="When job was created."
    )
    completed_at: datetime | None = Field(
        None,
        alias="completedAt",
        description="When job was dead-lettered.",
    )
    last_error_code: str | None = Field(
        None,
        alias="lastErrorCode",
        description="Last machine-readable error code.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobId": "550e8400-e29b-41d4-a716-446655440000",
                "queueName": "emails",
                "jobType": "send_welcome_email",
                "attemptCount": 3,
                "maxAttempts": 3,
                "dlqReason": "SMTP_TIMEOUT",
                "createdAt": "2026-05-01T12:00:00Z",
                "completedAt": "2026-05-01T12:05:00Z",
                "lastErrorCode": "SMTP_TIMEOUT",
            }
        },
    }


class ListJobsResponse(BaseModel):
    """Response for listing jobs with optional filtering."""

    jobs: list[JobSummary] = Field(
        ..., description="Array of job summaries matching the filter criteria."
    )
    total: int = Field(
        ..., description="Total number of jobs matching filters (for pagination)."
    )
    limit: int = Field(
        ..., description="Limit parameter from request (max results per page)."
    )
    offset: int = Field(
        ..., description="Offset parameter from request (pagination position)."
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobs": [
                    {
                        "jobId": "550e8400-e29b-41d4-a716-446655440000",
                        "queueName": "emails",
                        "jobType": "send_welcome_email",
                        "status": "AVAILABLE",
                        "attemptCount": 0,
                        "maxAttempts": 3,
                        "runAt": "2026-05-01T12:00:00Z",
                        "createdAt": "2026-05-01T12:00:00Z",
                        "completedAt": None,
                    }
                ],
                "total": 1,
                "limit": 100,
                "offset": 0,
            }
        },
    }


class DLQListResponse(BaseModel):
    """Response for listing dead-lettered jobs."""

    jobs: list[DLQJobSummary] = Field(
        ..., description="Array of dead-lettered job summaries."
    )
    total: int = Field(..., description="Total number of dead-lettered jobs.")
    limit: int = Field(..., description="Limit parameter from request.")
    offset: int = Field(..., description="Offset parameter from request.")

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "jobs": [
                    {
                        "jobId": "550e8400-e29b-41d4-a716-446655440000",
                        "queueName": "emails",
                        "jobType": "send_welcome_email",
                        "attemptCount": 3,
                        "maxAttempts": 3,
                        "dlqReason": "SMTP_TIMEOUT",
                        "createdAt": "2026-05-01T12:00:00Z",
                        "completedAt": "2026-05-01T12:05:00Z",
                        "lastErrorCode": "SMTP_TIMEOUT",
                    }
                ],
                "total": 1,
                "limit": 100,
                "offset": 0,
            }
        },
    }


class QueueMetricsResponse(BaseModel):
    """Queue-level metrics snapshot."""

    queue_name: str = Field(..., alias="queueName", description="Queue name.")
    total_jobs: int = Field(
        ..., alias="totalJobs", description="Total jobs ever created in this queue."
    )
    available_count: int = Field(
        ...,
        alias="availableJobs",
        description="Jobs in AVAILABLE status (ready to claim).",
    )
    pending_jobs: int = Field(
        ...,
        alias="pendingJobs",
        description="Jobs in PENDING status (scheduled for future).",
    )
    leased_jobs: int = Field(
        ...,
        alias="leasedJobs",
        description="Jobs in LEASED status (currently processing).",
    )
    succeeded_jobs: int = Field(
        ...,
        alias="succeededJobs",
        description="Jobs in SUCCEEDED status (completed successfully).",
    )
    retry_wait_jobs: int = Field(
        ...,
        alias="retryWaitJobs",
        description="Jobs in RETRY_WAIT status (waiting for retry).",
    )
    dead_lettered_jobs: int = Field(
        ...,
        alias="deadLetteredJobs",
        description="Jobs in DEAD_LETTERED status (failed permanently).",
    )
    oldest_available_age_seconds: int | None = Field(
        None,
        alias="oldestAvailableAgeSeconds",
        description="Age in seconds of oldest AVAILABLE job in this queue. Null if no jobs are currently AVAILABLE.",
    )

    model_config = {
        "populate_by_name": True,
        "json_schema_extra": {
            "example": {
                "queueName": "emails",
                "totalJobs": 10,
                "availableJobs": 3,
                "pendingJobs": 1,
                "leasedJobs": 2,
                "succeededJobs": 2,
                "retryWaitJobs": 1,
                "deadLetteredJobs": 1,
                "oldestAvailableAgeSeconds": 42,
            }
        },
    }
