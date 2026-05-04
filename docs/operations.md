# Operations and Runbook

## Daily Development Start

```powershell
.\.venv\Scripts\Activate.ps1
docker compose up
python -m uvicorn app.main:app --reload
```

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

Coverage areas include enqueue behavior, idempotency, worker claim semantics, and state transition validation.
