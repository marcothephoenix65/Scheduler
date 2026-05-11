# Architecture and Guarantees

## Overview

Scheduler is a durable backend job queue built around a single FastAPI service
and PostgreSQL as the source of truth.

The service exposes producer, worker, inspection, DLQ, and metrics endpoints.
Workers are external processes that call the worker API to claim jobs and then
acknowledge success or failure.

When configured, the `/api/*` routes require API key headers: `X-API-Key` for producer and worker calls, `X-Admin-Api-Key` for admin calls. Health, readiness, and metrics stay public.

## Core Components

- `app.main`: FastAPI app wiring plus health and readiness checks.
- `app.api.jobs`: enqueue route definitions.
- `app.api.workers`: claim, heartbeat, success, and failure routes.
- `app.api.admin`: job detail, job list, DLQ list, queue metrics, and DLQ requeue.
- `app.api.metrics`: Prometheus metrics endpoint.
- `app.core.state`: shared state transition and lease ownership checks.
- `app.core.retry`: retry policy resolution and jittered backoff.
-- `app.core.idempotency`: canonical semantic enqueue request hashing.
- `app.models`: SQLAlchemy models for jobs and execution history.

## Delivery Model

The system provides at-least-once delivery.

Implications:

- A job can run more than once if a worker crashes or a lease expires.
- Job handlers must be idempotent.
- The system favors recovery over exactly-once execution.
- Worker acknowledgements are accepted only from the current lease owner.

## Enqueue Flow

1. Producer calls `POST /api/jobs`.
2. The service computes a request hash from the semantic enqueue request: `queueName`, `jobType`, `payload`, `runAt`, `priority`, and `maxAttempts`. JSON key order inside `payload` does not affect the hash.
3. If an idempotency key is present, the service checks existing jobs in the
  same queue and compares the semantic request hash.
4. The job is inserted as `AVAILABLE` if due now, otherwise `PENDING`.
5. Queue metrics are refreshed and the persisted job id is returned.

## Worker Claim Flow

1. Worker calls `POST /api/worker/claim` with `workerId`, queues, and limit.
2. Scheduler selects eligible jobs using `FOR UPDATE SKIP LOCKED`.
3. Eligible jobs are due `AVAILABLE`, due `PENDING`, due `RETRY_WAIT`, or
   expired `LEASED` jobs.
4. Each claimed job is transitioned to `LEASED`.
5. Attempt count is incremented and execution history is recorded.
6. Worker receives payload, attempt number, and lease expiration.

This row-locking pattern lets multiple workers claim from the same queues
without blocking each other or double-claiming the same row.

## Lease Recovery

Lease recovery is lazy. There is no background sweeper in V1.

An expired `LEASED` job becomes claimable during a later claim request. The new
claim creates a new execution history row and moves ownership to the new worker.
If the original worker later tries to acknowledge the job, the lease ownership
check rejects it.

## Retry and DLQ

Workers report failure with `failureType`.

- `TRANSIENT`: retry while attempts remain.
- `PERMANENT`: move directly to `DEAD_LETTERED`.
- Exhausted attempts: move to `DEAD_LETTERED`.

Retry delay uses:

```text
min(max_backoff_seconds, initial_backoff_seconds * backoff_multiplier^(attempt - 1))
```

The raw delay is multiplied by a jitter factor from the configured min/max
jitter range, then floored to at least one second.

Dead-lettered jobs are isolated from active claiming until explicitly requeued.
Requeue resets `attemptCount` to `0`, clears lease and error fields, and
retains the original `runAt` value.

## Correctness Guarantees

- Durable enqueue: jobs are committed before enqueue response.
- Single active lease owner: leased jobs require owner and expiration fields.
- Concurrent claim safety: row locks prevent duplicate active claims.
- Crash recovery: expired leases can be reclaimed.
- Stale ack protection: wrong-owner success/failure/heartbeat requests fail.
- Idempotent enqueue: duplicate submissions can return an existing job.
- Retry bounds: attempts stop at `maxAttempts`.
- DLQ isolation: exhausted and permanent failures leave active queues.
- Attempt audit: claim, heartbeat, retry, success, and DLQ metadata are recorded.

## Current Scope

Included:

- API-only administration through OpenAPI, JSON endpoints, and metrics.
- PostgreSQL persistence.
- Sync SQLAlchemy access.
- Docker Compose for local PostgreSQL.
- Tests for API behavior, retry logic, state transitions, metrics, and
  property-based invariants.
- Standard-library demo scripts for lifecycle, crash recovery, and concurrent
  worker validation.

Not included in V1:

- Cron expression parsing
- DAG or workflow orchestration
- Redis or Kafka transport
- Multi-tenant scheduling fairness
- Web dashboard

## Handler Guidance

Handlers must be safe to run more than once.

Example pattern:

```python
def handle_payment(job):
    existing = Payment.get_by_id(job.payload["payment_id"])
    if existing:
        return

    charge_card(job.payload["amount"], job.payload["card_token"])
    Payment.create(job.payload["payment_id"])
```
