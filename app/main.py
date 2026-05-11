from fastapi import FastAPI, Depends, Header, HTTPException, status
from sqlalchemy import text

from app.db import SessionLocal
from app.api.jobs import router as jobs_router
from app.api.workers import router as workers_router
from app.api.admin import router as admin_router
from app.api.metrics import router as metrics_router
from app.core.config import settings


def _auth_header(name: str | None) -> str | None:
    # Helper to normalize header values (None or stripped string)
    if name is None:
        return None
    return name.strip()


def require_api_key(x_api_key: str | None = Header(None, alias="X-API-Key")) -> None:
    """Require a matching `X-API-Key` header if `settings.api_key` is set.

    If `settings.api_key` is not configured, this check is a no-op to preserve
    backwards compatibility for local development and tests.
    """
    configured = _auth_header(settings.api_key)
    if not configured:
        return None

    provided = _auth_header(x_api_key)
    if not provided or provided != configured:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or missing API key")


def require_admin_key(
    x_admin_api_key: str | None = Header(None, alias="X-Admin-Api-Key"),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
) -> None:
    """Require admin privileges for sensitive admin endpoints.

    Priority:
    - If `settings.admin_api_key` is set, require `X-Admin-Api-Key` to match it.
    - Else if `settings.api_key` is set, accept `X-API-Key` matching it.
    - If neither is set, this is a no-op.
    """
    admin_config = _auth_header(settings.admin_api_key)
    api_config = _auth_header(settings.api_key)

    if admin_config:
        provided = _auth_header(x_admin_api_key)
        if not provided or provided != admin_config:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="invalid or missing admin API key")
        return None

    if api_config:
        provided = _auth_header(x_api_key)
        if not provided or provided != api_config:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or missing API key")

    return None


description = """
## A Reliable Job Scheduler

Durable backend job scheduling built with FastAPI and PostgreSQL.

### Authentication

- Producer and worker routes under `/api/*` require `X-API-Key` when `API_KEY` is configured.
- Admin routes under `/api/*` require `X-Admin-Api-Key` when `ADMIN_API_KEY` is configured.
- Health, readiness, and Prometheus metrics endpoints remain public.

### Core Features

- **Reliable Delivery**: At-least-once semantics with automatic retries and dead-letter queue fallback
- **Idempotent Enqueue**: Request deduplication via idempotency keys prevents duplicate job creation
- **Worker Leasing**: Distributed worker coordination with automatic timeout recovery
- **Priority Queues**: Jobs support configurable priority levels for processing order
- **Scheduled Jobs**: Future-date scheduling with automatic availability transitions
- **Observable**: Prometheus metrics for job throughput, latencies, and queue depth
- **Failure Handling**: Configurable retry policies with exponential backoff and dead-letter queue routing

### Swagger Workflow

Use the examples in each operation to try the common flow:

1. **Enqueue a job** with `POST /api/jobs`.
2. **Claim work** with `POST /api/worker/claim`.
3. **Heartbeat or finish** with the worker job endpoints.
4. **Inspect and recover** with the admin endpoints.
5. **Monitor** Prometheus metrics at `GET /metrics`.

### Request/Response Format

All JSON payloads use **camelCase** field names. Timestamps are ISO 8601 UTC.
Validation errors use FastAPI's standard `422` response shape. State, ownership, and lease conflicts return `409`.
"""

openapi_tags = [
    {
        "name": "Health",
        "description": "Process-level and database readiness checks for load balancers and local smoke tests.",
    },
    {
        "name": "Producer API",
        "description": "Create immediate or scheduled jobs, with optional queue-scoped idempotency. Requires `X-API-Key` when configured.",
    },
    {
        "name": "Worker API",
        "description": "Claim jobs, extend leases, and report success or failure from distributed workers. Requires `X-API-Key` when configured.",
    },
    {
        "name": "Admin API",
        "description": "Inspect jobs, list queues, review dead-lettered jobs, and requeue failed work. Requires `X-Admin-Api-Key` when configured.",
    },
    {
        "name": "Observability",
        "description": "Runtime metrics. Prometheus `/metrics` is intentionally excluded from OpenAPI.",
    },
]

app = FastAPI(
    title="Reliable Job Scheduler API",
    description=description,
    version="1.0.0",
    openapi_tags=openapi_tags,
    servers=[
        {
            "url": "http://127.0.0.1:8000",
            "description": "Local development server",
        }
    ],
    swagger_ui_parameters={
        "defaultModelsExpandDepth": 2,
        "displayRequestDuration": True,
        "filter": True,
        "tryItOutEnabled": True,
    },
    contact={
        "name": "Job Scheduler Support",
        "url": "https://github.com/marcothephoenix65/Scheduler",
    },
    license_info={
        "name": "Unlicense",
        "url": "https://unlicense.org",
    },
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

    Returns OK if the API process is running.
    """
    return {"status": "ok"}


@app.get(
    "/ready",
    tags=["Health"],
    summary="Readiness check",
    description="Returns the readiness status after verifying the database is reachable.",
    response_description="Service readiness indicator",
)
def ready() -> dict[str, str]:
    """
    Readiness check for scheduler traffic.

    Returns OK only after a lightweight PostgreSQL query succeeds.
    """
    with SessionLocal() as session:
        session.execute(text("SELECT 1"))

    return {"status": "ok"}


app.include_router(jobs_router, prefix="/api",
                   tags=["Producer API"], dependencies=[Depends(require_api_key)])
app.include_router(workers_router, prefix="/api",
                   tags=["Worker API"], dependencies=[Depends(require_api_key)])
# Admin endpoints are operator-level; require admin key (see Settings.admin_api_key)
app.include_router(admin_router, prefix="/api",
                   tags=["Admin API"], dependencies=[Depends(require_admin_key)])
app.include_router(metrics_router, tags=["Observability"])
