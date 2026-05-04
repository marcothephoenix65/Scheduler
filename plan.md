Plan
What this project actually is
Do not let it collapse into “scheduled tasks with a table.” The spec is explicit: the core is a durable backend job system with leasing, retries, idempotency, and DLQ isolation. It should honestly claim at-least-once delivery, not exactly-once.
Recommended V1 shape
Build a single sync Python service stack around:
	• FastAPI for producer/admin/worker endpoints
	• PostgreSQL as the source of truth
	• SQLAlchemy 2.0 + Alembic
	• a separate worker process
	• OpenAPI docs only, no admin UI
	• all timestamps from Postgres NOW()
	• no async for V1
	• Docker Compose for local deployment
	• Prometheus metrics and structured logs.
That is the right call. Sync Python keeps the concurrency model narrower and easier to defend in interviews.
Implementation phases
Phase 1 — Nail the correctness contract first
Before writing code, define these in one README or design doc:
	• delivery guarantee = at-least-once
	• one active lease per job at a time
	• stale workers cannot ack
	• worker crashes must not lose jobs
	• same idempotency key + same request returns same job
	• same idempotency key + different request is a conflict
	• exhausted jobs go to DLQ, not infinite retry.
Phase 2 — Design the data model
Create the PostgreSQL schema first:
	• jobs
	• job_execution_history
	• optionally separate dead_letter_entries table, though V1 can be status-driven if you want simplicity
	• idempotency info either in jobs or a dedicated table.
Minimum important columns in jobs:
	• job_id
	• queue_name
	• job_type
	• payload_json
	• status
	• run_at
	• attempt_count
	• max_attempts
	• lease_owner
	• lease_expires_at
	• idempotency_key
	• request_hash
	• last_error_code
	• last_error_message
	• timestamps.
Also add the real indexes early, especially:
	• (status, run_at)
	• (queue_name, status, run_at, priority desc, created_at)
	• (lease_expires_at)
	• unique idempotency index.
Phase 3 — Implement the state machine
This is the backbone:
	• PENDING
	• AVAILABLE
	• LEASED
	• SUCCEEDED
	• RETRY_WAIT
	• DEAD_LETTERED
	• optional CANCELLED.
Enforce legal transitions transactionally. Do not let endpoints hand-wave state changes. Every mutation should check current state + lease ownership where relevant.
Phase 4 — Build the enqueue path with idempotency
Implement POST /api/jobs first.
Behavior:
	• validate request
	• canonicalize payload and hash it
	• if idempotency_key exists:
		○ same key + same hash → return original job
		○ same key + different hash → 409 Conflict
	• immediate jobs become AVAILABLE
	• future jobs become PENDING.
This endpoint is one of the biggest recruiting signals, because it shows you understood duplicate submission instead of just queueing blindly.
Phase 5 — Build worker claim with leasing
This is the hardest and most important path.
Implement POST /api/worker/claim using:
	• select eligible jobs
	• FOR UPDATE SKIP LOCKED
	• set them to LEASED
	• set lease_owner
	• set lease_expires_at
	• insert execution history
	• commit
	• return claimed jobs.
This is the core concurrency story. If this part is weak, the project is weak.
Phase 6 — Add heartbeat and ack semantics
Implement:
	• heartbeat endpoint
	• success endpoint
	• failure endpoint.
Rules:
	• only the current lease owner can heartbeat or ack
	• lease must still be valid
	• stale workers get rejected
	• success clears lease and marks SUCCEEDED
	• transient failure computes retry and moves to RETRY_WAIT
	• exhausted/permanent failure moves to DEAD_LETTERED.
This is where you prevent the classic bug: old worker finishes late and tries to ack after reclaim.
Phase 7 — Add retries and DLQ
Implement retry policy per queue/job type:
	• max_attempts
	• initial_backoff
	• multiplier
	• max_backoff
	• jitter.
For V1, keep DLQ requeue simple:
	• same payload only
	• no payload edit flow yet.
Good. Payload editing is operationally useful, but it bloats V1 and complicates audit semantics.
Phase 8 — Handle lease expiration recovery
Use both of these, lightly:
	• lazy recovery during claim
	• a sweeper daemon thread inside the worker process that periodically finds expired leased jobs and returns them to AVAILABLE.
That is a good pragmatic design. Not elegant in the abstract, but strong for V1.
Phase 9 — Expose admin/inspection endpoints
You need API endpoints for:
	• job detail
	• list/filter jobs
	• DLQ list
	• DLQ requeue
	• queue overview metrics.
Do not waste time on a dashboard. The spec explicitly says OpenAPI docs only for V1.
Phase 10 — Add observability
Collect real metrics:
	• jobs enqueued/succeeded/failed/dead-lettered
	• claim rate
	• retry rate
	• duplicate enqueue hits
	• lease expiration count
	• queue depth by status
	• oldest available job age
	• p50/p95 enqueue/claim latency
	• end-to-end latency.
This matters because your demo and resume bullets need numbers, not “it worked on my laptop.”
Phase 11 — Testing, especially crash semantics
Minimum test ladder:
Unit tests
	• backoff calculation
	• state transition validation
	• failure classification
	• idempotency hash matching
	• lease ownership checks.
Integration tests
	• enqueue → claim → success
	• transient failure → retry → success
	• repeated failure → DLQ
	• duplicate enqueue same key same payload dedupes
	• duplicate enqueue same key different payload conflicts
	• two workers race, only one gets each job
	• expired lease can be reclaimed
	• stale ack rejected after reclaim.
Failure-injection tests
	• worker crashes after claim
	• worker completes side effect then crashes before ack
	• DB rollback during claim
	• heartbeats stop and lease expires.
Property-based tests
Add Hypothesis for the invariants the addendum called out.
That is a strong differentiator. Most student projects skip this.
Suggested build order
Do it in this order, not randomly:
	1. schema + migrations
	2. models + enums + constraints
	3. enqueue with idempotency
	4. claim with leasing
	5. success/failure ack
	6. retry logic + backoff
	7. lease sweeper + heartbeat
	8. DLQ + requeue
	9. metrics/logging
	10. integration + property tests
	11. Docker/demo script
That ordering minimizes rework.
What to cut ruthlessly
Do not add:
	• cron parser
	• fancy UI
	• DAG workflows
	• Redis unless absolutely necessary
	• Kafka ambitions
	• multi-tenant fairness complexity
	• async rewrite.
That stuff makes the project broader and weaker.
What will make this project look strong
The project becomes compelling if your demo clearly shows:
	• duplicate enqueue dedupes correctly
	• concurrent workers do not double-claim
	• worker crash leads to lease expiry and reclaim
	• transient failure retries with backoff
	• poison job lands in DLQ
	• stale worker ack gets rejected
	• full attempt history is visible.
That is the real proof.
Ruthless verdict
Your win condition is not “I built a queue.”
Your win condition is: I built a system with believable failure semantics and can explain exactly what happens when things go wrong.
If you want, I can turn this into a week-by-week implementation roadmap or a repo/folder structure with milestone checklist.

From <https://chatgpt.com/g/g-p-69d87546e7f4819192b447c061fb274c-project/c/69e12fdc-8fa4-83ea-bc3d-7f2743e0baf9> 
