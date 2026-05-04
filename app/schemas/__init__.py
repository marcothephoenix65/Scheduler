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
