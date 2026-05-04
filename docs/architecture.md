# Architecture and Guarantees

## Overview

Scheduler is a durable job queue foundation with FastAPI and PostgreSQL.

Core properties:

- Durable enqueue persistence
- Lease-based worker claiming
- Retry and dead-letter handling
- Idempotent submission support
- Job inspection and queue metrics endpoints

## Delivery Model

The system provides at-least-once delivery.

Implications:

- A job can run more than once under failure conditions
- Handlers must be idempotent
- The system favors safety and recovery over exactly-once processing
- Worker acknowledgements are authorized by the current lease owner, not by hidden server-side affinity

## Worker Leasing

Workers claim jobs using database row locking with `FOR UPDATE SKIP LOCKED`.

Flow:

1. Worker calls `POST /api/worker/claim`.
2. Scheduler locks eligible rows and leases them atomically.
3. Scheduler records execution history for the attempt.
4. Scheduler returns the claimed jobs and lease expiration to the worker.
5. If a worker dies, lease expiration returns jobs to claimable state.

This prevents permanently lost jobs when workers crash mid-execution.

## Correctness Guarantees

- Durable enqueue: job persisted before enqueue response.
- Single active lease: one active lease owner per job at a time.
- Automatic recovery: expired leases become claimable again.
- Idempotent submission: duplicate requests can safely deduplicate.
- Retry safety: transient failures are retried until policy is exhausted.
- DLQ isolation: permanently failing jobs are removed from the active queue.
- Observability: queue state, DLQ contents, and per-queue metrics are available through the API.

## Handler Guidance

Design handlers as idempotent.

Example pattern:

```python
def handle_payment(job):
    existing = Payment.get_by_id(job.payload["payment_id"])
    if existing:
        return

    charge_card(job.payload["amount"], job.payload["card_token"])
    Payment.create(job.payload["payment_id"])
```
