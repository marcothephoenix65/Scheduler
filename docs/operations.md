# Operations and Runbook

## Daily Development Start

```powershell
.\.venv\Scripts\Activate.ps1
docker compose up -d
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Then open:

- `http://127.0.0.1:8000/docs`
- `http://127.0.0.1:8000/health`
- `http://127.0.0.1:8000/ready`
- `http://127.0.0.1:8000/metrics`

Use `/health` for process liveness checks and `/ready` for scheduler traffic
checks that confirm PostgreSQL is reachable.

If `API_KEY` or `ADMIN_API_KEY` are configured, the `/api/*` endpoints in the
Swagger UI and the smoke tests below need matching headers.

## Environment

Create a `.env` file with the required database URL:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

Optional:

```env
API_KEY=replace-with-your-api-key
ADMIN_API_KEY=replace-with-your-admin-api-key
LEASE_DURATION_SECONDS=60
INITIAL_BACKOFF_SECONDS=5
BACKOFF_MULTIPLIER=3
MAX_BACKOFF_SECONDS=600
BACKOFF_JITTER_MIN_FACTOR=0.8
BACKOFF_JITTER_MAX_FACTOR=1.2
RETRY_OVERRIDES_BY_QUEUE={"emails":{"initial_backoff_seconds":10,"backoff_multiplier":2,"max_backoff_seconds":300}}
RETRY_OVERRIDES_BY_JOB_TYPE={"send_email":{"initial_backoff_seconds":5,"backoff_multiplier":4,"max_backoff_seconds":900}}
```

`RETRY_OVERRIDES_BY_QUEUE` and `RETRY_OVERRIDES_BY_JOB_TYPE` are JSON objects.
Job-type overrides take precedence over queue overrides when both exist.

## Docker

Start PostgreSQL:

```powershell
docker compose up -d
```

Stop PostgreSQL:

```powershell
docker compose down
```

Build and run the API image directly:

For local development it's recommended to run the API with `uvicorn` while
Postgres runs in Docker Compose. If you run the API container directly,
ensure the container can reach the Postgres instance (localhost inside the
container is not the host). On Docker Desktop you can use `host.docker.internal`.

```powershell
# Example DATABASE_URL for a container that can reach a host Postgres instance
DATABASE_URL=postgresql+psycopg://app:app@host.docker.internal:5433/scheduler
docker build -t scheduler-app .
docker run --rm -p 8000:8000 --env-file .env scheduler-app
```

## Database Reset

This deletes local database data.

```powershell
docker compose down -v
docker compose up -d
python -m alembic upgrade head
```

## Tests

Run the full test suite with automatic database setup:

```powershell
.\scripts\test.ps1
```

Or run tests manually (test database migrations are applied automatically by the
test fixture):

```powershell
python -m pytest
```

Run lint checks:

```powershell
ruff check .
```

Run a focused file:

```powershell
python -m pytest tests/test_workers_api.py
```

Coverage is configured in `pytest.ini` with terminal missing-line reporting.

Coverage areas include:

- Enqueue and idempotency behavior
- Worker claim ordering and lease recovery
- Heartbeat, success, and failure guards
- Retry policy and DLQ transitions
- Admin inspection endpoints
- Prometheus metrics
- Property-based state invariants

## Smoke Test

Enqueue a job:

```powershell
$body = @{
    queueName = "smoke"
    jobType = "demo"
    payload = @{ id = 1 }
    maxAttempts = 3
} | ConvertTo-Json -Depth 5

$headers = @{ "X-API-Key" = "<your-api-key>" }

$job = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/jobs -Headers $headers -Body $body -ContentType "application/json"
$job
```

Claim it:

```powershell
$claimBody = @{
    workerId = "smoke-worker"
    queueNames = @("smoke")
    limit = 1
} | ConvertTo-Json

$claim = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/worker/claim -Headers $headers -Body $claimBody -ContentType "application/json"
$claim
```

Mark success:

```powershell
$successBody = @{ workerId = "smoke-worker" } | ConvertTo-Json
$claimedJobId = ($claim.claimedJobs)[0].jobId

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/worker/jobs/$claimedJobId/success" -Headers $headers -Body $successBody -ContentType "application/json"
```

Inspect it:

```powershell
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/api/jobs/$claimedJobId" -Headers $headers
```

## Demo Scripts

The demo scripts use only the Python standard library and expect the API at
`http://127.0.0.1:8000` unless `SCHEDULER_API_URL` or `--base-url` is set.

```powershell
python scripts/demo_lifecycle.py
python scripts/demo_crash_recovery.py
python scripts/demo_concurrent_workers.py --jobs 100 --workers 10
```

If your local API requires an API key, set the environment variables before
running a demo. Example (PowerShell):

```powershell
$env:SCHEDULER_API_KEY = "<your-api-key>"
python scripts/demo_lifecycle.py
```

The crash recovery demo waits for the current lease to expire. For a shorter
local run, start the API with a short lease and deterministic retry delay:

```powershell
$env:LEASE_DURATION_SECONDS = "2"
$env:INITIAL_BACKOFF_SECONDS = "1"
$env:BACKOFF_JITTER_MIN_FACTOR = "1"
$env:BACKOFF_JITTER_MAX_FACTOR = "1"
python -m uvicorn app.main:app --reload
```

## Common Checks

- Queue depth: `GET /api/queues/{queue_name}/metrics`
- Dead-lettered jobs: `GET /api/dlq`
- Job history: `GET /api/jobs/{job_id}`
- Prometheus metrics: `GET /metrics`

## Troubleshooting

`Settings` validation fails on startup:

- Confirm `.env` exists.
- Confirm `DATABASE_URL` is populated.

Database connection fails:

- Confirm `docker compose up` is running.
- Confirm the URL uses host port `5433`.
- Confirm migrations have been applied.

Migration fails with "Can't locate revision":

- The database has a migration recorded that doesn't exist in the codebase.
- Reset the database: `docker compose down -v && docker compose up -d && python -m alembic upgrade head`

Worker cannot ack:

- Confirm the job is still `LEASED`.
- Confirm the `workerId` matches the current `leaseOwner`.
- For heartbeat failures, confirm the lease has not expired.

Duplicate enqueue returns `409`:

- The same queue and `idempotencyKey` already exist with a different semantic
    enqueue request (queueName, jobType, payload, runAt, priority, or
    maxAttempts). Use the original request or a new idempotency key.
