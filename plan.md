This plan tracks how to prove the system's invariants, not just run random tests.
---

# Correctness validation plan

## 1. Define the invariants explicitly

Before tests, write the invariants. Otherwise you are testing behavior without knowing what "correct" means.

Use these as your core invariants:

```text
1. A job is claimable only if:
   - status in AVAILABLE/PENDING/RETRY_WAIT and run_at <= now
   - OR status == LEASED and lease_expires_at < now

2. Claiming a job atomically transitions it to LEASED.

3. Claiming increments attempt_count exactly once.

4. A leased job must have:
   - lease_owner != null
   - lease_expires_at != null

5. A worker can heartbeat/success/failure only if:
   - status == LEASED
   - lease_owner == worker_id
   - lease_expires_at >= now

6. Success transitions:
   LEASED -> SUCCEEDED
   and clears lease fields.

7. Transient failure transitions:
   LEASED -> RETRY_WAIT
   and clears lease fields.

8. Permanent failure or max attempts transitions:
   LEASED -> DEAD_LETTERED
   and clears lease fields.

9. Expired leased jobs can be reclaimed by another worker.

10. A stale worker cannot ack after another worker reclaims the job.

11. Idempotency:
   same key + same payload => same job / deduplicated
   same key + different payload => conflict

12. No two workers should successfully claim the same active lease.
```

These are the claims you need to prove.

---

## 2. Run static/basic checks first

Run these before system tests:

```bash
python -m pytest
```

Then:

```bash
python -m pytest --cov=app --cov-report=term-missing
```

Then run the configured lint check:

```bash
ruff check .
```

If a type checker is added later, run it here. Do not add new tooling just to
finish this validation pass; tests and demos matter more.

---

## 3. Add targeted tests for the two recent changes

These are mandatory because you just changed correctness behavior.

### Test A: expired lease cannot success-ack

Scenario:

```text
job is LEASED by worker-1
lease_expires_at is in the past
worker-1 calls success
expect 409 lease expired
job remains LEASED
```

This catches the exact bug you fixed.

### Test B: expired lease cannot failure-ack

Scenario:

```text
job is LEASED by worker-1
lease_expires_at is in the past
worker-1 calls failure
expect 409 lease expired
job remains LEASED
```

### Test C: valid lease can still success-ack

You need the positive case too:

```text
job is LEASED by worker-1
lease_expires_at is in the future
worker-1 calls success
expect SUCCEEDED
```

### Test D: valid lease can still failure-ack

```text
job is LEASED by worker-1
lease_expires_at is in the future
worker-1 calls failure
expect RETRY_WAIT or DEAD_LETTERED depending on failure type/max attempts
```

Why this matters: a fix that blocks expired leases could accidentally break valid acks.

---

## 4. Run full lifecycle integration tests

You need a test/demo for each real lifecycle:

### Happy path

```text
enqueue -> claim -> success -> inspect
```

Expected:

```text
AVAILABLE/PENDING -> LEASED -> SUCCEEDED
attempt_count == 1
lease_owner == null
lease_expires_at == null
completed_at != null
history has succeeded attempt
```

### Scheduled job path

```text
enqueue with future run_at -> claim before run_at -> no job
wait/force run_at <= now -> claim -> success
```

Expected:

```text
not claimable before run_at
claimable after run_at
```

### Retry path

```text
enqueue -> claim -> transient failure -> RETRY_WAIT -> claim before nextRunAt -> no job -> claim after nextRunAt -> success
```

Expected:

```text
run_at updated to retry time
attempt_count increments on second claim
lease fields cleared during RETRY_WAIT
```

### DLQ path

```text
enqueue max_attempts=1 -> claim -> transient failure -> DEAD_LETTERED
```

or:

```text
enqueue -> claim -> permanent failure -> DEAD_LETTERED
```

Expected:

```text
status == DEAD_LETTERED
dlq_reason exists
completed_at exists
lease fields cleared
```

### DLQ requeue path

```text
dead-letter job -> requeue -> claim -> success/failure
```

Expected:

```text
DEAD_LETTERED -> AVAILABLE
attempt_count reset to 0 (grants full retry budget again)
dlq_reason cleared
lease fields cleared
completion time cleared
last error fields cleared
```

**Decision**: Requeue resets `attemptCount` to 0, giving the job a fresh retry budget. This allows operators to fix underlying issues and retry exhausted jobs.

---

## 5. Run worker crash/recovery tests

This is the most important correctness category for your project.

### Crash before ack

```text
worker-1 claims job
worker-1 dies
lease expires
worker-2 claims job
worker-2 succeeds
```

Expected:

```text
attempt_count == 2
lease_owner changes from worker-1 to worker-2
final status == SUCCEEDED
```

### Stale worker after reclaim

```text
worker-1 claims job
lease expires
worker-2 reclaims job
worker-1 tries success
expect 409 not lease owner
worker-2 succeeds
```

This proves the stale-worker story.

### Late ack before reclaim

This is the subtle one:

```text
worker-1 claims job
lease expires
no one has reclaimed yet
worker-1 tries success
expect 409 lease expired
```

This is now part of your core guarantee.

---

## 6. Run concurrency tests

This is where project correctness actually earns credibility.

### Same job race

```text
create 1 AVAILABLE job
start 10 workers claiming from same queue
assert only 1 worker gets it
```

Expected:

```text
exactly one claim
job status == LEASED
attempt_count == 1
```

### Many jobs, many workers

```text
create 100 AVAILABLE jobs
start 10 workers
each loops claim -> success
```

Expected:

```text
100 jobs SUCCEEDED
0 jobs stuck LEASED
no duplicate successful completion
attempt_count == 1 for each unless intentionally retried
```

### Mixed retries

```text
create 100 jobs
workers randomly succeed/fail transiently
eventually all either SUCCEEDED or DEAD_LETTERED
```

Expected:

```text
no impossible state
attempt_count <= max_attempts
no job stays LEASED forever unless lease has not expired
```

---

## 7. Validate idempotency

This is another core claim.

Test these:

```text
same queue + same idempotency key + same payload
=> deduplicated response, same job_id
```

```text
same queue + same idempotency key + different payload
=> 409 conflict
```

```text
different queue + same idempotency key
=> allowed, if your uniqueness is queue-scoped
```

Your DB model appears to use a unique index on `(queue_name, idempotency_key)`, so queue-scoped idempotency is the honest claim. 

---

## 8. Validate DB constraints and impossible states

Try to create invalid states directly at DB/model level where practical.

Examples:

```text
status == LEASED but lease_owner is null
```

Expected:

```text
DB rejects it
```

Your model has a check constraint requiring lease fields when status is `LEASED`.  Good. Test that it actually fires in your DB.

Also verify:

```text
attempt_count >= 0
max_attempts >= 1
```

Those are also DB constraints in the model. 

---

## 9. Validate metrics do not lie

You do not need perfect Prometheus coverage, but do basic sanity.

Run a demo and check `/metrics` after:

```text
enqueue 3 jobs
claim 3
success 1
transient fail 1
permanent fail 1
```

Verify counters roughly show:

```text
jobs_claimed_total += 3
jobs_succeeded_total += 1
jobs_failed_total += 2
jobs_retried_total += 1
jobs_dead_lettered_total += 1
```

Do not obsess over every metric. Just prove they are wired.

---

## 10. Do a clean-machine smoke test

This is non-negotiable.

From a fresh clone or clean local directory:

```bash
docker compose up -d
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Then verify:

```text
GET /health
GET /docs
GET /metrics
POST /api/jobs
POST /api/worker/claim
POST /api/worker/jobs/{job_id}/success
GET /api/jobs/{job_id}
```

The key test is:

> Can a stranger follow the README and run it without you explaining anything?

If no, the project is not packaged.

---

# Demo scripts

## 1. `scripts/demo_lifecycle.py`

Proves:

```text
enqueue -> claim -> success
enqueue -> claim -> transient failure -> retry -> success
enqueue -> claim -> permanent failure -> DLQ
```

## 2. `scripts/demo_crash_recovery.py`

Proves:

```text
worker claims
worker crashes
lease expires
new worker reclaims
old worker ack rejected
new worker succeeds
```

## 3. `scripts/demo_concurrent_workers.py`

Proves:

```text
many workers
many jobs
no double-claim
all jobs terminal
```

These scripts prove the whole system behavior across the public API.

---

# Final checklist before freezing

Your project is "fully validated" when this is true:

```text
[ ] Full pytest suite passes
[ ] Expired success ack rejected
[ ] Expired failure ack rejected
[ ] Valid success/failure still works
[ ] Same-job worker race passes
[ ] Many-worker/many-job test passes
[ ] Crash recovery demo works
[ ] Stale worker after reclaim is rejected
[ ] Retry lifecycle works
[ ] DLQ lifecycle works
[ ] Idempotency same-payload dedupe works
[ ] Idempotency different-payload conflict works
[ ] Metrics endpoint reflects basic counters
[ ] README commands work from clean checkout
[ ] Swagger docs match actual behavior
[ ] Resume bullets are written
[ ] You can explain tradeoffs in 90 seconds
```

## Blunt priority

Do this order:

```text
1. Keep the targeted expired-lease and valid-lease tests green.
2. Run full pytest.
3. Run the lifecycle, crash-recovery, and concurrent-worker demos.
4. Verify README clean-machine commands on a fresh database volume.
5. Keep Swagger docs, README, and `docs/` references in sync with code.
6. Freeze project.
7. Move to DSA.
```

That is the path to "system correctness" without falling back into feature creep.
