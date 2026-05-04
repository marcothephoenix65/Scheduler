# Operations and Runbook

## Daily Development Start

```powershell
.\.venv\Scripts\Activate.ps1
docker compose up
python -m uvicorn app.main:app --reload
```

Then open:

- `http://127.0.0.1:8000/docs` for the OpenAPI UI
- `http://127.0.0.1:8000/health` for a quick readiness check

## Docker

Start services:

```powershell
docker compose up
```

Stop services:

```powershell
docker compose down
```

Build and run API container directly:

```powershell
docker build -t scheduler-app .
docker run --rm -p 8000:8000 --env-file .env scheduler-app
```

## Database Reset (Destructive)

```powershell
docker compose down -v
docker compose up
python -m alembic upgrade head
```

## Tests

Run all tests:

```powershell
python -m pytest
```

Coverage areas include enqueue behavior, idempotency, worker claim semantics, DLQ requeueing, and state transition validation.

## Common API Checks

- Use `POST /api/jobs` to enqueue a job and confirm the returned `jobId`.
- Use `POST /api/worker/claim` to verify claim behavior across multiple workers.
- Use `GET /api/jobs/{job_id}` to inspect attempt history and error details.
- Use `GET /api/queues/{queue_name}/metrics` to check queue depth and oldest job age.
- Use `POST /api/dlq/jobs/{job_id}/requeue` to move a dead-lettered job back into service.
