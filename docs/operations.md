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
- `http://127.0.0.1:8000/metrics`

## Environment

Create `.env` from the example:

```powershell
Copy-Item .env.example .env
```

Required:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

Optional:

```env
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

```powershell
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

Run all tests:

```powershell
python -m pytest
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

$job = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/jobs -Body $body -ContentType "application/json"
$job
```

Claim it:

```powershell
$claimBody = @{
    workerId = "smoke-worker"
    queueNames = @("smoke")
    limit = 1
} | ConvertTo-Json

$claim = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/worker/claim -Body $claimBody -ContentType "application/json"
$claim
```

Mark success:

```powershell
$successBody = @{ workerId = "smoke-worker" } | ConvertTo-Json
$claimedJobId = ($claim.claimedJobs)[0].jobId

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/worker/jobs/$claimedJobId/success" -Body $successBody -ContentType "application/json"
```

Inspect it:

```powershell
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/api/jobs/$claimedJobId"
```

Inspect:

```powershell
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/api/jobs/$claimedJobId"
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

Worker cannot ack:

- Confirm the job is still `LEASED`.
- Confirm the `workerId` matches the current `leaseOwner`.
- For heartbeat failures, confirm the lease has not expired.

Duplicate enqueue returns `409`:

- The same queue and `idempotencyKey` already exist with a different payload
  hash. Use the original payload or a new idempotency key.
