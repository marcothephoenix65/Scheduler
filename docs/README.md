# Scheduler Documentation Index

This folder contains the canonical documentation for the Scheduler project.

When `API_KEY` or `ADMIN_API_KEY` are configured, `/api/*` routes require the matching headers: `X-API-Key` for producer and worker routes, `X-Admin-Api-Key` for admin routes. Health, readiness, and metrics stay public.

## Reading Order

1. [Developer setup](development.md) - install dependencies, start PostgreSQL,
   apply migrations, and run tests.
2. [Operations and runbook](operations.md) - day-to-day commands, smoke tests,
   demo scripts, and troubleshooting.
3. [Architecture and guarantees](architecture.md) - reliability model, leasing,
   retry behavior, and current project scope.
4. [API reference](api.md) - detailed request and response behavior.
5. [API endpoints summary](api_endpoints.md) - compact endpoint inventory.
6. [Job state machine](state-machine.md) - lifecycle states and legal
   transitions.
7. [Idempotency guide](idempotency.md) - queue-scoped idempotency behavior.
8. [Database schema and indexes](database.md) - tables, constraints, indexes,
   and migration commands.

## Local Links

- Health check: `GET /health`
- Readiness check: `GET /ready`
- Prometheus metrics: `GET /metrics`
- OpenAPI UI: `http://127.0.0.1:8000/docs`
- ReDoc UI: `http://127.0.0.1:8000/redoc`

## Local Startup

```powershell
.\.venv\Scripts\Activate.ps1
docker compose up -d db
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Use [development.md](development.md) for first-time setup. Use
[operations.md](operations.md) for smoke tests, demo scripts, and routine
maintenance commands.
