# Development

This page describes how to set up a development environment, run the app locally, and run the test suite.

Prerequisites

- Python 3.10+ (the project virtual environment uses the local Python interpreter)
- Docker (for running PostgreSQL during development)

Local setup

1. Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```powershell
python -m pip install -r requirements.txt
```

3. Copy and configure environment variables:

```powershell
Copy-Item .env.example .env
```

4. Start development database (recommended):

```powershell
docker compose up -d db
```

Apply database migrations

```powershell
python -m alembic upgrade head
```

Run the app

```powershell
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the OpenAPI UI.

Testing

Run the full test suite:

```powershell
python -m pytest -q
```

Notes

- The test suite defaults `DATABASE_URL` to `postgresql+psycopg://app:app@localhost:5433/scheduler_test` in `tests/conftest.py` when not explicitly set.
- Environment-driven settings are defined in `app/core/config.py`.
- If you change models, add an Alembic migration under `alembic/versions/`.

Contributing

- Follow the repository's style for tests and schemas.
- Run tests and linters before creating pull requests.
