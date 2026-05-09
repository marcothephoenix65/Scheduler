# Scheduler

Durable job scheduler and queue foundation built with FastAPI, PostgreSQL,
SQLAlchemy, and Alembic.

The project is focused on backend job reliability: durable enqueue, safe worker
claiming, retry backoff, idempotency, dead-letter handling, and inspection APIs.
It is not a cron parser, workflow engine, or admin dashboard.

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

Create a `.env` file with at least the database URL:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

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
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

7. Open the local docs and health check.

```text
http://localhost:8000/docs
http://localhost:8000/health
```

Expected health response:

```json
{"status":"ok"}
```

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

## Configuration

Environment variables are loaded from `.env`.

Required:

- `DATABASE_URL`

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

- Docs index: [docs/README.md](docs/README.md)

Development and contributor docs:

- Developer setup: [docs/development.md](docs/development.md)
- API endpoints summary: [docs/api_endpoints.md](docs/api_endpoints.md)

For the canonical local startup and API doc links, use [docs/README.md](docs/README.md).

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
