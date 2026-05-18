# Development

This page describes how to set up a development environment, run the app
locally, and run the test suite.

## Prerequisites

- Python 3.10+
- Docker with Docker Compose

## Local Setup

1. Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```powershell
python -m pip install -r requirements.txt
python -m pip install -r requirements-dev.txt
```

3. Create local configuration:

```powershell
Copy-Item .env.example .env
```

The minimum required value is:

```env
DATABASE_URL=postgresql+psycopg://app:app@localhost:5433/scheduler
```

Add `API_KEY` and `ADMIN_API_KEY` to `.env` if you want the secured API flow in
Swagger UI and the runbook examples.

4. Start PostgreSQL:

```powershell
docker compose up -d db
```

## Database Setup

The Compose service creates the `scheduler` database and, on fresh volumes, the
`scheduler_test` database from `db/initdb/01-create-test-db.sql`.

If you already had a Docker volume before that init script existed, create the
test database manually:

```powershell
docker compose exec db psql -U app -c "CREATE DATABASE scheduler_test;"
```

Apply migrations to the application database:

```powershell
python -m alembic upgrade head
```

To reset the database (useful if migrations are in a broken state):

```powershell
docker compose down -v
docker compose up -d db
python -m alembic upgrade head
```

## Running the App

```powershell
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the OpenAPI UI.

If API keys are configured, supply `X-API-Key` for producer and worker calls
and `X-Admin-Api-Key` for admin calls.

## Testing

Run the full test suite using the provided script (handles database setup automatically):

```powershell
.\scripts\test.ps1
```

Or run tests manually:

```powershell
python -m pytest
```

Run lint checks with Ruff:

```powershell
ruff check .
```

The test suite is configured to use the `scheduler_test` database in
`tests/conftest.py`. The test script automatically applies migrations to the
test database before running tests.

## Notes

- Environment-driven settings are defined in `app/core/config.py`.
- If you change SQLAlchemy models, add an Alembic migration under
  `alembic/versions/`.
- Keep JSON examples in camelCase to match the public API aliases.
