Project
Reliable Job Scheduler / Queueing System
A backend system that lets applications enqueue jobs, schedule them for later, process them with workers, retry failures safely, prevent duplicate execution with idempotency keys, and quarantine poison jobs in a dead-letter queue.
In plain English:
	• app says: “send this email,” “resize this image,” “run this report,” or “charge this payment later”
	• your system stores the job durably
	• workers claim jobs without stepping on each other
	• failed jobs retry with backoff
	• duplicate submits do not create duplicate side effects
	• permanently bad jobs go to a DLQ for inspection

Why this is strong for SWE recruiting
It gives you clean answers to:
	• “Tell me about a system you designed.”
	• “How did you ensure reliability?”
	• “What happens if a worker crashes mid-job?”
	• “How did you prevent duplicate work?”
	• “How did you coordinate concurrent workers?”
	• “How did you handle retries and poison jobs?”
	• “How did you test failure scenarios?”
It signals:
	• backend systems thinking
	• concurrency control
	• durable state management
	• failure semantics
	• correctness under crashes
	• operational maturity
	• realistic production tradeoffs

Forced verdict on scope
Do not build “cron with a UI.”
That is weak.
The project is not:
	• a calendar-like scheduler
	• a simple delayed task table
	• a wrapper over Celery/BullMQ/SQS
The project is:
	a durable job orchestration backend with claim leasing, retry semantics, idempotency protection, and dead-letter handling.
That is the spine.

Core concept
Clients submit jobs.
Examples:
	• send welcome email
	• generate invoice PDF
	• resize image
	• sync CRM account
	• recompute analytics report
	• webhook delivery retry
Your system must:
	• accept jobs now or scheduled for the future
	• persist them durably
	• make them visible to workers when eligible
	• let exactly one worker lease a job at a time
	• requeue the job if the worker dies or the lease expires
	• retry transient failures with backoff
	• prevent duplicate submission / duplicate side effects
	• move hopeless jobs to a DLQ after max attempts
	• expose inspection and operational controls

High-level requirements
Functional
Must support:
	• enqueue job
	• schedule job for future execution
	• fetch/claim available job
	• lease extension / heartbeat
	• mark success
	• mark failure with retry
	• move exhausted jobs to DLQ
	• inspect job state/history
	• requeue DLQ jobs manually
	• enforce idempotency key on submission
Nonfunctional
Must support:
	• durable persistence
	• safe concurrent workers
	• worker crash recovery
	• bounded duplicate processing risk
	• clear state transitions
	• measurable latency and throughput
	• auditability / observability

Correctness model
Be precise here. Do not lie and say “exactly once.”
What you can realistically claim
Your system provides:
	• durable enqueue
	• at-least-once delivery
	• single active lease per job at a time under DB correctness assumptions
	• idempotent submission via idempotency keys
	• safe retry semantics
	• DLQ isolation for poison jobs
What you should not claim
Do not claim:
	• exactly-once execution
	• zero duplicates under all crash scenarios
Because if a worker completes the external side effect and crashes before acking success, the job may be retried. That is the classic distributed systems reality.
The honest line is:
	The scheduler provides at-least-once execution, and relies on idempotent handlers or downstream idempotency to make repeated delivery safe.
That sentence is senior-sounding because it is true.

V1 scope
This is the minimum serious version.
V1 must include
	• durable job storage in PostgreSQL
	• enqueue API
	• scheduled execution (run_at)
	• worker polling / claiming
	• lease ownership with expiration
	• heartbeat / lease renewal
	• success / failure completion APIs
	• retry with exponential backoff
	• max attempts
	• dead-letter queue
	• idempotency keys on enqueue
	• admin inspection endpoints
	• metrics
	• integration tests for crash/lease/retry behavior
	• Dockerized local deployment
V1 must not include
	• cron-expression parser
	• distributed consensus
	• priorities across many tenants with fairness guarantees
	• DAG workflows
	• sharding
	• Kafka-scale ambitions
	• fake frontend-heavy dashboarding
Do not bloat it.

Recommended stack
Backend
	• Python 3.12 
	• FastAPI for producer/admin/worker APIs 
	• Pydantic v2 for request/response validation 
	• SQLAlchemy 2.0 for persistence and transaction management 
	• Alembic for schema migrations 
Persistence
	• PostgreSQL as the durable source of truth 
Worker execution
	• Separate Python worker process polling PostgreSQL-backed queues 
	• Shared queue tables with transactional claim logic using FOR UPDATE SKIP LOCKED 
Testing
	• pytest 
	• pytest-asyncio if using async flows 
	• integration tests against PostgreSQL via Docker Compose or testcontainers 
Infra / observability
	• Docker Compose 
	• Prometheus metrics 
	• structured logging 
	• optional Redis only for future extensions, not required for V1 
Admin surface
	• thin FastAPI + Jinja admin UI, or API-only with OpenAPI docs
	
Core entities
1. Job
Represents a unit of work.
Fields:
	• job_id UUID
	• queue_name
	• job_type
	• payload_json
	• status
	• priority
	• run_at
	• attempt_count
	• max_attempts
	• lease_owner
	• lease_expires_at
	• last_error_code
	• last_error_message
	• created_at
	• updated_at
	• completed_at
	• idempotency_key nullable unique within scope
	• dedupe_scope optional
	• dlq_reason nullable
2. Job execution history
Immutable execution log.
Fields:
	• execution_id
	• job_id
	• attempt_number
	• worker_id
	• leased_at
	• lease_expired_at
	• heartbeat_count
	• started_at
	• finished_at
	• result_status
	• error_code
	• error_message
	• next_retry_at
3. Dead-letter entry
Can be separate table or status within jobs. Cleaner to use separate table snapshot.
Fields:
	• dlq_id
	• job_id
	• queue_name
	• job_type
	• payload_json
	• final_attempt_count
	• failure_reason
	• moved_at
	• original_created_at
4. Idempotency record
If you want strict dedupe tracking separate from jobs.
Fields:
	• idempotency_key
	• request_hash
	• job_id
	• created_at
	• scope

Job lifecycle
Use a finite state machine. This is crucial.
States
	• PENDING — accepted but not yet eligible because run_at is in future
	• AVAILABLE — eligible to be claimed
	• LEASED — claimed by worker, lease active
	• SUCCEEDED — completed successfully
	• RETRY_WAIT — failed but scheduled for retry later
	• DEAD_LETTERED — permanently failed and moved to DLQ
	• CANCELLED — optional admin cancellation
You can simplify by folding PENDING and RETRY_WAIT into timing logic, but explicit states are easier to reason about.
Allowed transitions
	• enqueue immediate job: AVAILABLE
	• enqueue future job: PENDING
	• time reaches run_at: PENDING -> AVAILABLE
	• claim by worker: AVAILABLE -> LEASED
	• success ack: LEASED -> SUCCEEDED
	• transient failure with attempts left: LEASED -> RETRY_WAIT
	• retry time arrives: RETRY_WAIT -> AVAILABLE
	• failure with no attempts left: LEASED -> DEAD_LETTERED
	• lease expiration without ack: LEASED -> AVAILABLE
	• admin cancel before success: AVAILABLE/PENDING/RETRY_WAIT -> CANCELLED
Do not allow illegal transitions. Enforce them transactionally.

Leasing model
This is one of the project’s core hard parts.
Why leasing exists
If a worker just “takes” a job and dies, the job is lost.
A lease solves that:
	• worker claims job
	• worker owns it only until lease_expires_at
	• if worker dies and does not heartbeat, another worker can reclaim it later
Lease rules
	• exactly one active lease per job
	• claim sets lease_owner and lease_expires_at
	• worker must heartbeat before lease expires for long-running jobs
	• success/failure ack only valid from current lease owner
	• if lease expires, job becomes reclaimable
	• stale worker cannot ack after another worker has reclaimed the job
Lease duration
Example:
	• default lease: 30 seconds
	• heartbeat every 10 seconds
	• configurable per queue or per job type
This gives you good discussion around latency vs duplicate risk.

Claiming algorithm
This is where race conditions matter.
Goal
Multiple workers poll concurrently. Only one should get each job.
Recommended DB-based claiming pattern
Use PostgreSQL row-level locking.
Example idea:
	1. select eligible jobs:
		○ status = AVAILABLE
		○ run_at <= now()
		○ ordered by priority desc, created_at asc
	2. lock rows with FOR UPDATE SKIP LOCKED
	3. update selected rows to:
		○ LEASED
		○ set lease_owner
		○ set lease_expires_at
		○ increment attempt history entry if needed
	4. commit transaction
	5. return claimed jobs
This is real systems content.
Why SKIP LOCKED
Without it, workers block each other.
With it, each worker skips rows another worker is currently trying to claim.
That is a strong interview talking point.

Retry model
Be disciplined about failure categories.
Failure classes
Transient failure
Examples:
	• network timeout
	• rate-limited downstream
	• temporary DB outage
	• 503 from dependency
Action:
	• retry with backoff
Permanent failure
Examples:
	• invalid payload schema
	• missing required field
	• unsupported job type
	• impossible business precondition
Action:
	• no retry, move directly to DLQ or fail terminally
Retry policy
Per queue or job type:
	• max_attempts
	• initial_backoff_ms
	• backoff_multiplier
	• max_backoff_ms
	• optional jitter
Example:
	• attempt 1 failure -> retry in 5s
	• attempt 2 failure -> 15s
	• attempt 3 failure -> 45s
	• attempt 4 failure -> 135s
	• cap at 10m
Why jitter matters
Without jitter, many failed jobs retry simultaneously and create thundering herds.
That is good engineering signal.

Idempotency keys
This is another centerpiece.
Submission idempotency
Client can submit:
	• idempotency_key = "payment-123-capture"
If the same request is sent again:
	• do not create a second job
	• return the original job_id
Required behavior
If a client retries enqueue due to timeout, duplicate jobs must not appear.
Correct design
Store:
	• idempotency_key
	• canonical request hash
	• linked job_id
If the same key comes in:
	• same request hash -> return existing job
	• different request hash -> reject with conflict
This is important.
Otherwise a malicious or buggy client can reuse a key for a different payload.
Execution idempotency
Separate concept:
Even if the queue retries a job, the handler may need downstream idempotency too.
Example:
	• sending an email may tolerate duplicates poorly
	• charging a card definitely must not duplicate
So the system should expose:
	• attempt number
	• stable job id
	• stable dedupe token for handler use

Dead-letter queue
Do not treat DLQ as a trash can. It is an operational quarantine.
When a job goes to DLQ
	• exceeded max attempts
	• permanent validation failure
	• unsupported handler type
	• repeated lease timeouts beyond threshold, optionally
	• admin force-move
DLQ features
	• inspect payload
	• inspect full attempt history
	• inspect last error
	• retry / replay manually
	• clone to new job after payload fix
	• purge old DLQ entries by retention policy
Strong talking point
DLQ is where “bad jobs stop poisoning throughput.”
That is the operational reason it exists.

Queue semantics
You need to define ordering honestly.
Recommended stance
Within a queue:
	• prefer priority first
	• then FIFO among same priority and same eligibility time
But do not promise strict global ordering under concurrent workers and retries.
Because retries and lease expirations destroy naive ordering guarantees.
Honest claim:
	Best-effort priority-aware FIFO among currently eligible jobs.
That is believable and correct.

API spec
1. Enqueue job
POST /api/jobs
Request:
{
  "queueName": "emails",
  "jobType": "send_welcome_email",
  "payload": {
    "userId": "u_123",
    "email": "user@example.com"
  },
  "runAt": "2026-04-07T15:00:00Z",
  "priority": 50,
  "maxAttempts": 5,
  "idempotencyKey": "welcome-email-u_123"
}
Response:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "status": "PENDING",
  "runAt": "2026-04-07T15:00:00Z",
  "deduplicated": false
}
Duplicate same key + same request:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "status": "PENDING",
  "runAt": "2026-04-07T15:00:00Z",
  "deduplicated": true
}
Duplicate same key + different payload:
409 CONFLICT

2. Poll/claim jobs
POST /api/worker/claim
Request:
{
  "workerId": "worker-3",
  "queueName": "emails",
  "maxJobs": 10,
  "leaseSeconds": 30
}
Response:
{
  "jobs": [
    {
      "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
      "jobType": "send_welcome_email",
      "payload": {
        "userId": "u_123",
        "email": "user@example.com"
      },
      "attemptNumber": 1,
      "leaseOwner": "worker-3",
      "leaseExpiresAt": "2026-04-07T15:00:30Z"
    }
  ]
}

3. Heartbeat / extend lease
POST /api/worker/jobs/{jobId}/heartbeat
Request:
{
  "workerId": "worker-3",
  "extendBySeconds": 30
}
Response:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "leaseExpiresAt": "2026-04-07T15:01:00Z"
}

4. Mark success
POST /api/worker/jobs/{jobId}/success
Request:
{
  "workerId": "worker-3",
  "resultMetadata": {
    "providerMessageId": "ses-abc-123"
  }
}
Response:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "status": "SUCCEEDED",
  "completedAt": "2026-04-07T15:00:12Z"
}

5. Mark failure
POST /api/worker/jobs/{jobId}/failure
Request:
{
  "workerId": "worker-3",
  "failureType": "TRANSIENT",
  "errorCode": "SMTP_TIMEOUT",
  "errorMessage": "provider timeout after 5s"
}
Response:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "status": "RETRY_WAIT",
  "attemptCount": 1,
  "nextRunAt": "2026-04-07T15:00:17Z"
}
If no attempts remain:
{
  "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
  "status": "DEAD_LETTERED",
  "dlqReason": "MAX_ATTEMPTS_EXCEEDED"
}

6. Get job details
GET /api/jobs/{jobId}
Response includes:
	• current state
	• payload
	• attempts
	• lease info
	• last error
	• execution history
	• DLQ status

7. List jobs
GET /api/jobs?queueName=emails&status=RETRY_WAIT
Supports filters:
	• queue
	• status
	• job type
	• created after/before
	• runAt after/before
	• idempotency key

8. DLQ list
GET /api/dlq?queueName=emails

9. Replay DLQ job
POST /api/dlq/{jobId}/requeue
Options:
	• requeue same payload
	• clone with edited payload
	• reset attempts

Data model
jobs table
jobs (
  job_id uuid primary key,
  queue_name varchar not null,
  job_type varchar not null,
  payload_json jsonb not null,
  status varchar not null,
  priority int not null default 0,
  run_at timestamptz not null,
  attempt_count int not null default 0,
  max_attempts int not null,
  lease_owner varchar null,
  lease_expires_at timestamptz null,
  idempotency_key varchar null,
  request_hash varchar null,
  last_error_code varchar null,
  last_error_message text null,
  dlq_reason varchar null,
  created_at timestamptz not null,
  updated_at timestamptz not null,
  completed_at timestamptz null
)
constraints
	• attempt_count >= 0
	• max_attempts >= 1
	• if status = LEASED, then lease_owner and lease_expires_at must be non-null
	• unique index on (queue_name, idempotency_key) where key is not null, if queue-scoped dedupe
	• maybe global or tenant-scoped depending on design
execution_history table
job_execution_history (
  execution_id uuid primary key,
  job_id uuid not null references jobs(job_id),
  attempt_number int not null,
  worker_id varchar not null,
  leased_at timestamptz not null,
  lease_expired_at timestamptz not null,
  heartbeat_count int not null default 0,
  started_at timestamptz not null,
  finished_at timestamptz null,
  result_status varchar null,
  error_code varchar null,
  error_message text null,
  next_retry_at timestamptz null
)
indexes
You need good indexes or this becomes fake.
Must have:
	• (status, run_at)
	• (queue_name, status, run_at, priority desc, created_at)
	• (lease_expires_at) for expired lease sweeps
	• (idempotency_key) unique as appropriate
	• (created_at) for admin queries

Core algorithms
Enqueue
	1. validate request
	2. canonicalize payload and hash request
	3. if idempotency key present:
		○ look up existing key
		○ if found and request hash matches, return existing job
		○ if found and hash differs, reject conflict
	4. insert job
	5. set status:
		○ AVAILABLE if run_at <= now
		○ else PENDING
	6. commit
Claim
	1. begin transaction
	2. select eligible rows:
		○ status in AVAILABLE
		○ run_at <= now
		○ queue matches
		○ ordered by priority desc, created_at asc
		○ FOR UPDATE SKIP LOCKED
	3. update selected jobs:
		○ status = LEASED
		○ lease_owner = workerId
		○ lease_expires_at = now + leaseDuration
	4. insert execution history rows
	5. commit
	6. return jobs
Lease expiration recovery
Two designs:
	• lazy recovery during claim
	• periodic sweeper
Best V1 answer: do both lightly.
Lazy
During claim, also consider:
	• jobs in LEASED where lease_expires_at < now
Reclaim them safely.
Sweeper
Background process periodically transitions expired leased jobs back to AVAILABLE or RETRY_WAIT based on policy.
Success ack
	1. verify job is LEASED
	2. verify lease_owner == workerId
	3. verify lease still valid
	4. update status to SUCCEEDED
	5. clear lease fields
	6. mark execution history success
	7. commit
Failure ack
	1. verify current lease ownership
	2. classify failure
	3. if permanent or attempts exhausted:
		○ DEAD_LETTERED
	4. else:
		○ compute next retry time
		○ RETRY_WAIT
		○ set run_at = nextRetryAt
	5. clear lease fields
	6. update error info and execution history
	7. commit

Retry backoff formula
Use simple exponential backoff with jitter.
Example:
delay = min(max_backoff, initial_backoff * multiplier^(attempt_count - 1))
jittered_delay = random between 0.5 * delay and 1.5 * delay
Or safer:
jittered_delay = delay * (0.8 to 1.2 random factor)
Store the actual computed next_run_at so behavior is observable.

Hard invariants
These are the soul of the project.
Invariant 1
A job has at most one active lease at a time.
Invariant 2
A worker cannot ack success/failure for a job it does not currently lease.
Invariant 3
A job is never lost due to worker crash; expired leases make it reclaimable.
Invariant 4
A job with the same idempotency key and same request payload is created at most once.
Invariant 5
A job exceeding retry budget is isolated in DLQ, not retried forever.
Invariant 6
Every attempt is auditable through execution history.
If your implementation does not clearly preserve these, the project is weak.

Edge cases you must handle
Submission
	• same idempotency key with different payload
	• missing required payload fields
	• runAt in the past
	• invalid queue name / job type
	• enormous payloads
Claiming
	• two workers poll simultaneously
	• worker crashes right after claim
	• expired leased job reclaimed while old worker is still alive but partitioned
	• starvation if high-priority jobs dominate
Completion
	• success arrives after lease expiry
	• stale worker tries to fail a job already reclaimed
	• duplicate success callback
	• failure arrives after job already DLQ’d or succeeded
Retry
	• max attempts = 1
	• retry delay overflow
	• downstream 429 vs 400 semantics
	• poison message that fails instantly every time
DLQ
	• replaying same broken payload endlessly
	• replay after code fix
	• admin editing payload before requeue
Operational
	• DB restart during claim transaction
	• clock skew across workers
	• metrics drift
	• long-running job heartbeats stopping temporarily

Testing plan
This project absolutely needs serious tests.
Unit tests
Test:
	• backoff calculation
	• failure classification
	• state transition validation
	• idempotency key conflict behavior
	• request hash matching
	• lease ownership checks
Integration tests
Test:
	• enqueue -> claim -> success
	• enqueue -> claim -> transient failure -> retry -> success
	• enqueue -> repeated failure -> DLQ
	• duplicate enqueue with same idempotency key returns same job
	• duplicate enqueue with different payload conflicts
	• two workers racing to claim only one gets each job
	• expired lease allows reclaim
	• stale worker ack rejected after reclaim
Failure-injection tests
These matter a lot.
Test:
	• worker crashes after claim before success
	• worker completes side effect but crashes before ack
	• DB transaction rollback during claim
	• heartbeats stop and lease expires
	• network timeout on ack causes retry possibility
Property-style tests
Very strong signal.
Examples:
	• no job is simultaneously leased by two workers
	• total terminal jobs = succeeded + dead_lettered + cancelled
	• attempts never exceed max attempts without entering DLQ
	• legal transition graph only

Metrics to collect
You need real numbers for resume bullets.
Core metrics
	• jobs enqueued
	• jobs succeeded
	• jobs failed
	• jobs dead-lettered
	• claim rate
	• retry rate
	• duplicate enqueue hits
	• average attempts per job
	• lease expiration count
Latency metrics
	• enqueue p50/p95
	• claim p50/p95
	• time from eligible to claimed
	• end-to-end completion latency
	• retry delay accuracy
Operational metrics
	• queue depth by status
	• oldest available job age
	• DLQ size
	• heartbeat extension count
	• stale ack rejection count

Admin surface
Keep it thin but useful.
Pages or endpoints
Queue overview
	• jobs by status
	• queue depth
	• oldest pending/available age
	• DLQ count
Job detail
	• payload
	• state
	• attempt history
	• lease owner
	• last error
	• idempotency key
DLQ view
	• reason
	• attempts
	• payload
	• replay button
Worker view
	• active workers
	• current leased jobs
	• recent heartbeats
This is enough. Do not waste time building a fancy frontend.

Security / access model
Minimal but real.
Roles
	• producer: enqueue jobs
	• worker: claim/heartbeat/ack
	• admin: inspect/requeue/cancel
	• observer: read-only metrics and status
Use API keys or JWT if you want, but do not let auth dominate the project.

Project architecture
Components
1. Producer API
Accepts job submissions.
2. Scheduler / queue service
Stores jobs, handles eligibility, supports claim semantics.
3. Worker runtime
Polls for jobs, executes handler, heartbeats, acks results.
4. Retry controller
Computes next retry schedule.
5. DLQ manager
Moves and requeues poison jobs.
6. Observability layer
Metrics, logs, traces, admin queries.

Good demo scenario
You need a demo that proves the hard parts.
Demo flow
	1. enqueue 5 email jobs and 2 report jobs
	2. submit duplicate enqueue with same idempotency key and show dedupe
	3. worker A claims jobs
	4. simulate transient failure on one job
	5. show retry scheduled with backoff
	6. simulate worker crash on another job by stopping heartbeats
	7. show lease expiry and worker B reclaim
	8. force a poison job to fail max attempts
	9. show it lands in DLQ
	10. inspect job history
	11. requeue from DLQ after editing payload
	12. show success
That is much better than a dashboard screenshot.

Strong resume bullet examples
	• Built a durable job scheduling system in Java/Spring Boot and PostgreSQL supporting delayed execution, worker leasing, retry backoff, idempotency-key deduplication, and dead-letter isolation for failed jobs.
	• Designed an at-least-once task queue with row-level leasing and lease-expiration recovery, preventing concurrent claims across workers and safely reassigning jobs after worker crashes.
	• Implemented retry orchestration with exponential backoff, failure classification, and execution-history auditing, exposing operational metrics for queue depth, retry rate, DLQ volume, and end-to-end latency.
	• Added idempotent enqueue semantics by enforcing request-hash validation on idempotency keys, preventing duplicate job creation under client retries and timeout scenarios.

Interview talking points
Design
“I wanted to build something where failure handling was the actual project, not an optional add-on. So I chose a durable job scheduler with at-least-once delivery, leasing, retries, and DLQ handling.”
Correctness
“I avoided claiming exactly-once execution because crash windows make that dishonest. Instead I made at-least-once delivery explicit and built idempotency both at submission time and for downstream handlers.”
Concurrency
“I used database row locking with SKIP LOCKED so multiple workers could poll concurrently without double-claiming the same job.”
Crash recovery
“If a worker dies after claiming, the job is not lost because its lease eventually expires and another worker can reclaim it.”
Tradeoff
“Longer leases reduce duplicate execution risk for slow jobs, but delay recovery from worker failure. Shorter leases improve recovery time but require heartbeats and increase stale-worker edge cases.”
Hard bug
“A stale worker attempted to ack success after its lease had expired and another worker had reclaimed the job. I fixed it by validating both lease owner and current lease validity at ack time.”

- Commit to sync Python (no async)
- All timestamps set by database `NOW()`, not application
- Drop Jinja admin UI, OpenAPI docs only
- Add Hypothesis property-based tests for the three invariants listed in the spec
- Define the sweeper explicitly: daemon thread inside the worker process, runs every N seconds, queries `status = LEASED AND lease_expires_at < NOW()`, transitions back to AVAILABLE
- DLQ requeue: same-payload only for V1, drop payload-edit feature

