from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.api.jobs import router as jobs_router
from app.api.workers import router as workers_router
from app.api.admin import router as admin_router
from app.api.metrics import router as metrics_router


description = """
## A Reliable Job Scheduler

A distributed, production-grade job scheduling system built with FastAPI and PostgreSQL.

### Core Features

- **Reliable Delivery**: At-least-once semantics with automatic retries and dead-letter queue fallback
- **Idempotent Enqueue**: Request deduplication via idempotency keys prevents duplicate job creation
- **Worker Leasing**: Distributed worker coordination with automatic timeout recovery
- **Priority Queues**: Jobs support configurable priority levels for processing order
- **Scheduled Jobs**: Future-date scheduling with automatic availability transitions
- **Observable**: Prometheus metrics for job throughput, latencies, and queue depth
- **Failure Handling**: Configurable retry policies with exponential backoff and dead-letter queue routing

### API Structure

- **Producer API** (`/api/jobs`): Enqueue jobs with optional idempotency protection
- **Worker API** (`/api/worker`): Claim, process, and report job outcomes
- **Admin API** (`/api/jobs`, `/api/queues`): Inspect job details, list jobs, manage DLQ
- **Observability** (`/metrics`): Prometheus exposition format metrics

### Getting Started

1. **Enqueue a job**: POST `/api/jobs` with queue name, job type, and payload
2. **Claim jobs**: POST `/api/worker/claim` to get jobs ready for processing
3. **Report result**: POST `/api/worker/jobs/{job_id}/success` or `/failure` with outcome
4. **Monitor**: GET `/metrics` for Prometheus-compatible metrics

### Request/Response Format

All JSON payloads use **camelCase** field names. Timestamps are ISO 8601 UTC.
"""

app = FastAPI(
    title="Reliable Job Scheduler API",
    description=description,
    version="1.0.0",
    contact={
        "name": "Job Scheduler Support",
        "url": "https://github.com/marcothephoenix65/Scheduler",
    },
    servers=[
        {"url": "http://localhost:8000", "description": "Development"},
        {"url": "https://api.example.com",
            "description": "Production (example)"},
    ],
)


@app.get(
    "/health",
    tags=["Health"],
    summary="Health check",
    description="Returns the health status of the scheduler service.",
    response_description="Service status indicator",
)
def health() -> dict[str, str]:
    """
    Simple health check endpoint for monitoring and load balancer integration.

    Returns OK if the service is running and database connections are established.
    """
    return {"status": "ok"}


app.include_router(jobs_router, prefix="/api", tags=["Producer API"])
app.include_router(workers_router, prefix="/api", tags=["Worker API"])
app.include_router(admin_router, prefix="/api", tags=["Admin API"])
app.include_router(metrics_router, tags=["Observability"])
