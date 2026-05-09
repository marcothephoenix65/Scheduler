# Scheduler Project Plan

## Project Purpose

Scheduler is a durable backend job scheduler and queueing system built to demonstrate production-style reliability mechanics.

The core idea is simple:

> Producers enqueue jobs. Workers claim jobs with leases. Failed jobs retry. Exhausted jobs move to a dead-letter queue. Operators can inspect, requeue, and monitor the system.

This project is intentionally focused on backend correctness, not UI polish or broad product surface area.

## System Scope

### In Scope

- FastAPI HTTP service
- PostgreSQL as the durable source of truth
- SQLAlchemy 2.0 models
- Alembic migrations
- Worker-facing claim, heartbeat, success, and failure APIs
- Lease-based worker ownership (verified by worker ID + lease expiration time)
- Lazy recovery of expired leases during claim
- Retry with exponential backoff and jitter
- Dead-letter queue isolation and requeue
- Idempotent enqueue behavior
- Job inspection APIs
- Queue metrics and Prometheus metrics
- Docker Compose local development
- Unit, integration, failure-injection, and invariant tests

### Out of Scope

- Cron expression parsing
- Distributed workflow DAGs
- Web dashboard
- Kafka/Redis transport
- Exactly-once execution
- Multi-region replication
- Multi-tenant fairness
- Full production authentication/authorization

This is not trying to be Airflow, Temporal, Celery, or Kafka. It is a focused reliability project showing the mechanics underneath durable job execution.

## Correctness Contract

The system should defend the following guarantees:

1. **Durable enqueue**
   - Once a job is committed to PostgreSQL, it should not disappear unless explicitly deleted by future functionality.

2. **At-least-once delivery**
   - A job may execute more than once after worker crashes or lease expiration.
   - The system does not claim exactly-once execution.

3. **Single active lease owner**
   - At any moment, a leased job should have one current owner.
   - Concurrent workers should not both successfully own the same active lease.

4. **Stale worker protection**
   - A worker that no longer owns the lease must not be able to heartbeat, succeed, or fail the job.

5. **Crash recovery**
   - If a worker claims a job and crashes before acknowledgement, the job becomes reclaimable after the lease expires.

6. **Retry discipline**
   - Transient failures retry up to `maxAttempts`.
   - Retry delay uses exponential backoff with jitter.

7. **Dead-letter isolation**
   - Permanently failed or exhausted jobs move to `DEAD_LETTERED`.
   - DLQ jobs are inspectable and requeueable.

8. **Idempotent enqueue**
   - Same queue + same idempotency key + same payload returns the original job.
   - Same queue + same idempotency key + different payload returns conflict.

## Current Status

V1 is implemented.

Completed areas:

- PostgreSQL schema and indexes
- Job and execution history models
- Job status state machine
- Enqueue API
- Worker claim API using row-level locking
- Heartbeat API
- Success acknowledgement API
- Failure acknowledgement API
- Retry policy resolution
- DLQ requeue
- Job detail/list APIs
- Queue metrics
- Prometheus metrics endpoint
- Dockerfile
- Docker Compose setup
- README and documentation set
- Lifecycle, crash-recovery, and concurrent-worker demo scripts
- Test coverage for core reliability paths

Current architectural choice:

- Lease recovery is **lazy**, not sweeper-based.
- Expired leased jobs are reclaimed when workers claim work.
- This keeps V1 simpler and easier to reason about.
- Tradeoff: an expired leased job may remain visibly `LEASED` until a worker polls that queue again.

## Current Validation Focus

The priority is keeping the project demonstrably runnable, inspectable, and
interview-ready. New work should preserve the correctness contract, keep the
tests green, and keep README/OpenAPI/docs examples synchronized with code.
