# Scheduler Project Plan

## Product Shape

Scheduler is a durable backend job system with leasing, retries, idempotency,
dead-letter isolation, metrics, and inspection APIs.

The V1 scope stays intentionally narrow:

- FastAPI service
- PostgreSQL source of truth
- SQLAlchemy 2.0 models and Alembic migrations
- External workers that interact through HTTP
- OpenAPI documentation
- Prometheus metrics
- Docker Compose for local PostgreSQL

Out of scope for V1:

- Cron parser
- Workflow DAG engine
- Redis or Kafka transport
- Web dashboard
- Async rewrite
- Multi-tenant fairness logic

## Correctness Contract

The system should continue to defend these guarantees:

- Delivery is at least once, not exactly once.
- A job has one active lease owner at a time.
- Stale workers cannot heartbeat or acknowledge after ownership changes.
- Worker crashes do not permanently lose jobs.
- Expired leases can be reclaimed.
- Same queue + same idempotency key + same payload returns the same job.
- Same queue + same idempotency key + different payload returns conflict.
- Transient failures retry within `maxAttempts`.
- Permanent or exhausted jobs move to the DLQ.

## Current Implementation Status

Completed:

- Core PostgreSQL schema and indexes
- `jobs` and `job_execution_history` models
- Job status enum and transition helper
- Enqueue endpoint with idempotency handling
- Worker claim endpoint using `FOR UPDATE SKIP LOCKED`
- Heartbeat endpoint
- Success and failure acknowledgement endpoints
- Jittered exponential retry policy
- DLQ requeue endpoint
- Job detail, list jobs, DLQ list, and queue metrics endpoints
- Prometheus metrics endpoint
- Dockerfile and Docker Compose setup
- API, integration, metrics, retry, idempotency, and property-based tests
- README and docs in `docs/`

Known implementation notes:

- Lease recovery is lazy during worker claim.
- `leaseToken` is returned by claim responses, but current lifecycle endpoints
  enforce ownership with `workerId`; heartbeat also validates lease expiry.
- The current idempotency hash is computed from the JSON `payload` object.

## Build Order Retained for Future Work

1. Keep schema, models, and migration changes first.
2. Add or modify state transitions before exposing route behavior.
3. Update API schemas and tests in the same change as endpoint behavior.
4. Extend metrics when adding a new operational path.
5. Update README and `docs/` with any public behavior change.

## Testing Priorities

High-value test areas:

- Enqueue, duplicate enqueue, and conflict behavior
- Concurrent worker claim behavior
- Expired lease reclaim
- Stale worker heartbeat/success/failure rejection
- Transient failure retry scheduling
- Permanent and exhausted failure DLQ transitions
- DLQ requeue behavior
- Attempt history accuracy
- Queue metrics and Prometheus metrics updates

## Next Practical Improvements

- Remove the duplicate DLQ requeue route definition so the code has a single
  owner for that endpoint.
- Decide whether `leaseToken` should become part of heartbeat/success/failure
  validation or be removed from the public response.
- Move enqueue initial status selection to `determine_initial_status` for one
  shared source of truth.
- Add a short demo script that exercises enqueue, claim, failure, retry, DLQ,
  requeue, and success.
- Add structured request logging around worker lifecycle endpoints.
