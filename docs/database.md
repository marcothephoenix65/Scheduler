# Database Schema and Indexes

PostgreSQL is the source of truth for jobs, leases, retry state, and execution
history.

The initial migration also enables `pgcrypto` so UUID primary keys can use
`gen_random_uuid()`.

## Tables

### jobs

Stores the durable job record and current lifecycle state.

Important columns:

- `job_id`: UUID primary key
- `queue_name`: logical queue
- `job_type`: producer-defined job type
- `payload_json`: JSONB payload
- `status`: `job_status` enum
- `priority`: higher values claim first
- `run_at`: schedule or retry eligibility timestamp
- `attempt_count`: number of lease attempts
- `max_attempts`: retry budget
- `lease_owner`: current worker id while leased
- `lease_expires_at`: current lease expiration
- `idempotency_key`: optional producer key
- `request_hash`: canonical payload hash
- `last_error_code`, `last_error_message`: latest failure metadata
- `dlq_reason`: dead-letter reason
- `created_at`, `updated_at`, `completed_at`: lifecycle timestamps

Constraints:

- `attempt_count >= 0`
- `max_attempts >= 1`
- `LEASED` jobs must have `lease_owner` and `lease_expires_at`
- `attempt_count` increases when a job is claimed, not when it is enqueued

### job_execution_history

Stores one row per claim attempt.

Important columns:

- `execution_id`: UUID primary key
- `job_id`: foreign key to `jobs`
- `attempt_number`: attempt number for this lease
- `worker_id`: worker that claimed the attempt
- `leased_at`: claim timestamp
- `lease_expired_at`: lease expiration tracked for the attempt
- `heartbeat_count`: number of heartbeat extensions
- `started_at`, `finished_at`: execution timing
- `result_status`: `SUCCEEDED`, `RETRY_WAIT`, or `DEAD_LETTERED`
- `error_code`, `error_message`: failure metadata
- `next_retry_at`: retry eligibility timestamp when applicable
- `lease_expired_at`: lease expiration snapshot for the attempt
- `heartbeat_count`: number of heartbeat extensions during the attempt

Rows cascade when the parent job is deleted.

## Indexes

- `ix_jobs_status_run_at` on `(status, run_at)`
- `ix_jobs_queue_status_run_priority_created` on
  `(queue_name, status, run_at, priority DESC, created_at)`
- `ix_jobs_lease_expires_at` on `lease_expires_at`
- `ux_jobs_queue_idempotency_key` unique on `(queue_name, idempotency_key)`
  where `idempotency_key IS NOT NULL`

These indexes support due-job polling, queue-specific priority claim order,
lease recovery scans, and safe idempotency checks.
The idempotency index is queue-scoped; `run_at` and `job_type` are not part of
the uniqueness key.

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

## Local Connection

The default Docker Compose database is:

```text
postgresql+psycopg://app:app@localhost:5433/scheduler
```

Host port `5433` maps to PostgreSQL port `5432` in the container.
