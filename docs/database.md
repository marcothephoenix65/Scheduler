# Database Schema and Indexes

## Tables

- `jobs`: queue metadata, payload, scheduling, lease ownership, attempt counters, status lifecycle
- `job_execution_history`: attempt-level execution records linked to `jobs`

## Key Indexes

- Partial unique index on `(queue_name, idempotency_key)` where key is not null
- Polling index on `(status, run_at)`
- Queue polling index on `(queue_name, status, run_at, priority DESC, created_at)`
- Lease expiration index on `lease_expires_at`

These indexes support high-throughput polling and safe deduplication.

## Migrations

Apply latest:

```powershell
python -m alembic upgrade head
```

Show current revision:

```powershell
python -m alembic current
```

Create migration after model changes:

```powershell
python -m alembic revision --autogenerate -m "describe change"
```

Rollback one migration:

```powershell
python -m alembic downgrade -1
```
