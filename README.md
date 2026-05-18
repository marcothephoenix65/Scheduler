# Scheduler

Durable job scheduler and queue foundation built with FastAPI, PostgreSQL,
SQLAlchemy, and Alembic.

The project is focused on backend job reliability: durable enqueue, safe worker
claiming, retry backoff, idempotency, dead-letter handling, and inspection APIs.
It is not a cron parser, workflow engine, or admin dashboard.

## Authentication

When `API_KEY` or `ADMIN_API_KEY` are configured in `.env`, `/api/*` routes require headers.

- Producer and worker routes use `X-API-Key`.
- Admin routes use `X-Admin-Api-Key`.
- `/health`, `/ready`, and `/metrics` remain public.

## Capabilities

- At-least-once job delivery semantics
- Durable PostgreSQL-backed job storage
- Priority-aware worker claiming with `FOR UPDATE SKIP LOCKED`
- Lease-based crash recovery for workers
- Stale worker acknowledgement protection through worker ID + lease expiry ownership checks
- Scheduled jobs through `runAt`
- Transient retry handling with jittered exponential backoff
- Dead-letter queue isolation and requeue support
- Idempotent enqueue protection scoped by queue and idempotency key
- Attempt-level execution history
- Queue inspection and Prometheus metrics endpoints

## Quick Start

Prerequisites: Python 3.10+ and Docker with Docker Compose.

1. Create and activate a virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies.

```powershell
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
```

3. Create local config.

Copy the example file, then review the database URL:

```powershell
Copy-Item .env.example .env
```

The minimum required value is:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

Add `API_KEY` and `ADMIN_API_KEY` if you want the API routes to require
authentication locally. The Swagger UI and smoke tests below use the same
headers.

Optional retry and lease settings are documented in [docs/operations.md](docs/operations.md).

4. Start PostgreSQL.

```powershell
docker compose up -d
```

5. Run migrations.

```powershell
python -m alembic upgrade head
```

6. Start the API.

```powershell
python -m uvicorn app.main:app --reload
```

7. Open the local docs and health/readiness checks.

```text
http://localhost:8000/docs
http://localhost:8000/health
http://localhost:8000/ready
```

Expected responses:

```json
{"status":"ok"}
```

The `/health` endpoint reports process liveness. The `/ready` endpoint runs a
lightweight database query and only returns `{"status":"ok"}` when PostgreSQL
is reachable.

## Running Tests

Run the full test suite with database migrations:

```powershell
.\scripts\test.ps1
```

See [docs/development.md](docs/development.md) for more details on the test setup.

## Clean-Machine Smoke Test

From a fresh clone or clean local directory, follow Quick Start, then verify
the public API from a second terminal.

```powershell
$base = "http://127.0.0.1:8000"
$apiKey = "<your-api-key>"
$headers = @{ "X-API-Key" = $apiKey }

Invoke-RestMethod "$base/health"
Invoke-RestMethod "$base/ready"
(Invoke-WebRequest "$base/docs").StatusCode
(Invoke-WebRequest "$base/metrics").StatusCode

$enqueueBody = @{
    queueName = "smoke"
    jobType = "smoke"
    payload = @{ ok = $true }
    maxAttempts = 3
} | ConvertTo-Json -Depth 5

$job = Invoke-RestMethod -Method Post -Uri "$base/api/jobs" -Headers $headers -Body $enqueueBody -ContentType "application/json"

$claimBody = @{
    workerId = "smoke-worker"
    queueNames = @("smoke")
    limit = 1
} | ConvertTo-Json -Depth 5

$claim = Invoke-RestMethod -Method Post -Uri "$base/api/worker/claim" -Headers $headers -Body $claimBody -ContentType "application/json"
$claimedJob = $claim.claimedJobs[0]

$successBody = @{
    workerId = "smoke-worker"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod -Method Post -Uri "$base/api/worker/jobs/$($claimedJob.jobId)/success" -Headers $headers -Body $successBody -ContentType "application/json"
Invoke-RestMethod "$base/api/jobs/$($job.jobId)" -Headers $headers
```

If you leave `API_KEY` unset in local development, omit the `-Headers` values.

The canonical job inspection endpoint is `GET /api/jobs/{job_id}`.

## API Surface

Producer:

- `POST /api/jobs` enqueues an immediate or scheduled job.

Worker:

- `POST /api/worker/claim` leases eligible jobs for a worker.
- `POST /api/worker/jobs/{job_id}/heartbeat` extends an active lease.
- `POST /api/worker/jobs/{job_id}/success` marks a leased job succeeded.
- `POST /api/worker/jobs/{job_id}/failure` records failure, retry, or DLQ.

Inspection and operations:

- `GET /api/jobs/{job_id}` returns job detail and execution history.
- `GET /api/jobs` lists jobs with queue/status filters.
- `GET /api/dlq` lists dead-lettered jobs.
- `POST /api/dlq/jobs/{job_id}/requeue` requeues a dead-lettered job.
- `GET /api/queues/{queue_name}/metrics` returns queue-level counts.
- `GET /metrics` returns Prometheus exposition format.

JSON request and response fields use camelCase aliases such as `queueName`,
`jobType`, `maxAttempts`, `workerId`, and `claimedJobs`.

## Minimal Workflow

Enqueue a job:

```powershell
$body = @{
    queueName = "emails"
    jobType = "send_welcome"
    payload = @{ to = "user@example.com" }
    maxAttempts = 3
    idempotencyKey = "welcome-user-123"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/jobs -Body $body -ContentType "application/json"
```

Claim work:

```powershell
$claim = @{
    workerId = "worker-1"
    queueNames = @("emails")
    limit = 5
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/worker/claim -Body $claim -ContentType "application/json"
```

## Demo Scripts

The demo scripts use only the Python standard library and expect the API to be
running at `http://127.0.0.1:8000`. Set `SCHEDULER_API_URL` or pass
`--base-url` to point them somewhere else.

```powershell
python scripts/demo_lifecycle.py
python scripts/demo_crash_recovery.py
python scripts/demo_concurrent_workers.py --jobs 100 --workers 10
```

`demo_lifecycle.py` proves:

- enqueue -> claim -> success
- enqueue -> claim -> transient failure -> retry -> success
- enqueue -> claim -> permanent failure -> DLQ

`demo_crash_recovery.py` proves:

- worker claims
- worker crashes
- lease expires
- new worker reclaims
- old worker ack rejected
- new worker succeeds

`demo_concurrent_workers.py` proves:

- many workers
- many jobs
- no double-claim
- all jobs terminal

The crash recovery demo waits for the configured lease duration. For a faster
local demo, start the API with a short lease and retry delay:

```powershell
$env:LEASE_DURATION_SECONDS = "2"
$env:INITIAL_BACKOFF_SECONDS = "1"
$env:BACKOFF_JITTER_MIN_FACTOR = "1"
$env:BACKOFF_JITTER_MAX_FACTOR = "1"
python -m uvicorn app.main:app --reload
```

## Configuration

Environment variables are loaded from `.env`.

Required:

- `DATABASE_URL`

Optional API keys:

- `API_KEY`
- `ADMIN_API_KEY`

Optional retry and lease settings:

- `LEASE_DURATION_SECONDS`, default `60`
- `INITIAL_BACKOFF_SECONDS`, default `5`
- `BACKOFF_MULTIPLIER`, default `3`
- `MAX_BACKOFF_SECONDS`, default `600`
- `BACKOFF_JITTER_MIN_FACTOR`, default `0.8`
- `BACKOFF_JITTER_MAX_FACTOR`, default `1.2`
- `RETRY_OVERRIDES_BY_QUEUE`, optional JSON object keyed by queue name
- `RETRY_OVERRIDES_BY_JOB_TYPE`, optional JSON object keyed by job type

The `db` service in `docker-compose.yml` maps host port `5433` to container
port `5432`.

## Testing

The test suite uses the `scheduler_test` database. A fresh Docker Compose
volume creates it automatically from `db/initdb/01-create-test-db.sql`, but it
still needs the current Alembic schema:

```powershell
$env:DATABASE_URL = "postgresql+psycopg://app:app@localhost:5433/scheduler_test"
python -m alembic upgrade head
Remove-Item Env:\DATABASE_URL
```

Run the full test suite:

```powershell
python -m pytest
```

Run lint checks with Ruff:

```powershell
ruff check .
```

The tests cover enqueue/idempotency behavior, state transitions, worker leasing,
heartbeat and acknowledgement guards, retry/DLQ behavior, metrics, and
property-based invariants.

## Documentation

Start with the docs index, then move through the references in this order:

1. Docs index: [docs/README.md](docs/README.md)
2. Development setup: [docs/development.md](docs/development.md)
3. Operations and runbook: [docs/operations.md](docs/operations.md)
4. Architecture and guarantees: [docs/architecture.md](docs/architecture.md)
5. API reference: [docs/api.md](docs/api.md)
6. API endpoint summary: [docs/api_endpoints.md](docs/api_endpoints.md)
7. Job state machine: [docs/state-machine.md](docs/state-machine.md)
8. Idempotency guide: [docs/idempotency.md](docs/idempotency.md)
9. Database schema and indexes: [docs/database.md](docs/database.md)

## Project Structure

```text
.
|- app/
|  |- api/
|  |- core/
|  |- db/
|  |- models/
|  `- schemas/
|- alembic/
|- docs/
|- tests/
|- docker-compose.yml
|- Dockerfile
|- requirements.txt
|- requirements-dev.txt
`- README.md
```
