# Scheduler

Reliable job scheduler and queue foundation built with FastAPI, PostgreSQL, SQLAlchemy, and Alembic.

## What This Is

This repository provides a durable scheduler and queue core with:

- At-least-once delivery semantics
- Safe concurrent worker claiming via database leasing
- Idempotent enqueue protection
- Explicit job state transitions
- Attempt-level execution history
- Admin and inspection endpoints for job detail, queue metrics, and DLQ operations

## Quick Start

1. Create and activate a virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies.

```powershell
python -m pip install -r requirements.txt
```

3. Create local config.

```powershell
Copy-Item .env.example .env
```

4. Start PostgreSQL.

```powershell
docker compose up
```

5. Run migrations.

```powershell
python -m alembic upgrade head
```

6. Start the API.

```powershell
python -m uvicorn app.main:app --reload
```

7. Open the interactive API docs.

```text
http://127.0.0.1:8000/docs
```

8. Check health.

```text
GET http://127.0.0.1:8000/health
```

Expected response:

```json
{"status":"ok"}
```

## Documentation

- [API Reference](docs/api.md)
- [Architecture and Guarantees](docs/architecture.md)
- [Job State Machine](docs/state-machine.md)
- [Idempotency Guide](docs/idempotency.md)
- [Database Schema and Indexes](docs/database.md)
- [Operations and Runbook](docs/operations.md)

## API Surface

The service exposes:

- `POST /api/jobs` for enqueueing jobs with optional idempotency keys
- `POST /api/worker/claim` for leasing eligible jobs to workers
- `POST /api/worker/jobs/{job_id}/heartbeat` for extending a lease
- `POST /api/worker/jobs/{job_id}/success` and `POST /api/worker/jobs/{job_id}/failure` for completion
- `GET /api/jobs/{job_id}`, `GET /api/jobs`, `GET /api/dlq`, and `GET /api/queues/{queue_name}/metrics` for inspection
- `POST /api/dlq/jobs/{job_id}/requeue` for replaying dead-lettered jobs

## Configuration

Environment variables are loaded from `.env`.

Default:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

The `db` service in `docker-compose.yml` maps host `5433` to container `5432`.

## Testing

Run all tests:

```powershell
python -m pytest
```

## Project Structure

```text
.
|- app/
|- alembic/
|- tests/
|- docs/
|- docker-compose.yml
|- Dockerfile
|- requirements.txt
|- README.md
```