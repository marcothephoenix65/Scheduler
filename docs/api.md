# API Reference

The FastAPI app is mounted from `app.main:app`.

Interactive documentation is available when the app is running:

- `GET /docs`
- `GET /redoc`

JSON bodies use camelCase field aliases. The Pydantic schemas also allow
snake_case internally, but client examples should use camelCase.

## Authentication

When configured, `/api/*` routes require API key headers:

- Producer and worker routes use `X-API-Key`.
- Admin routes use `X-Admin-Api-Key`.
- `/health`, `/ready`, and `/metrics` remain public.

Swagger UI does not inject these headers automatically, so include them in your
requests when testing against a secured local environment.

## Health

### GET /health

Returns service health.

### GET /ready

Returns service readiness after verifying the database is reachable.

Response:

```json
{"status":"ok"}
```

`/health` reports process liveness. `/ready` performs a lightweight
`SELECT 1` against PostgreSQL and is the endpoint that load balancers or
orchestrators should use for scheduler traffic readiness.

## Observability

### GET /metrics

Returns Prometheus exposition format for runtime counters, gauges, and
histograms.

Metric families include:

- `scheduler_jobs_enqueued_total`
- `scheduler_duplicate_enqueue_hits_total`
- `scheduler_jobs_claimed_total`
- `scheduler_jobs_succeeded_total`
- `scheduler_jobs_failed_total`
- `scheduler_jobs_retried_total`
- `scheduler_jobs_dead_lettered_total`
- `scheduler_lease_expirations_total`
- `scheduler_queue_job_depth`
- `scheduler_queue_oldest_available_job_age_seconds`
- `scheduler_enqueue_latency_seconds`
- `scheduler_claim_latency_seconds`
- `scheduler_job_end_to_end_latency_seconds`

## Producer Endpoints

### POST /api/jobs

Enqueue a job with optional schedule and idempotency protection.

Request:

```json
{
  "queueName": "emails",
  "jobType": "send_email",
  "payload": {
    "to": "user@example.com",
    "subject": "Welcome"
  },
  "runAt": "2026-05-05T14:30:00Z",
  "priority": 10,
  "maxAttempts": 3,
  "idempotencyKey": "email-user-123"
}
```

Fields:

- `queueName`: required string, 1-128 characters
- `jobType`: required string, 1-128 characters
- `payload`: required JSON object
- `runAt`: optional ISO timestamp; omitted jobs run immediately
- `priority`: optional integer, default `0`; higher values claim first
- `maxAttempts`: required integer, minimum `1`
- `idempotencyKey`: optional string, maximum 255 characters

Success response:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "AVAILABLE",
  "runAt": "2026-05-05T14:30:00Z",
  "deduplicated": false
}
```

Conflict response:

```json
{
  "detail": "Idempotency key conflict",
  "errorCode": "IDEMPOTENCY_CONFLICT",
  "idempotencyKey": "email-user-123"
}
```

Behavior:

- If `runAt` is omitted or due, the initial status is `AVAILABLE`.
- If `runAt` is in the future, the initial status is `PENDING`.
- Same queue + same `idempotencyKey` + same semantic request: return the original job with `deduplicated=true`.
- Same queue + same `idempotencyKey` + different semantic request: return `409 Conflict`.
- The duplicate check is queue-scoped; reuse a key only for one logical job
  submission.

## Worker Endpoints

### POST /api/worker/claim

Claim jobs for processing.

Request:

```json
{
  "workerId": "worker-1",
  "queueNames": ["emails", "webhooks"],
  "limit": 10
}
```

Fields:

- `workerId`: required string, 1-128 characters
- `queueNames`: required list of queue names
- `limit`: optional integer, default `2`

Response:

```json
{
  "claimedJobs": [
    {
      "jobId": "550e8400-e29b-41d4-a716-446655440000",
      "queueName": "emails",
      "jobType": "send_email",
      "payload": {
        "to": "user@example.com",
        "subject": "Welcome"
      },
      "attemptNumber": 1,
      "maxAttempts": 3,
      "leaseExpiresAt": "2026-05-05T14:35:00Z"
    }
  ],
  "totalClaimed": 1
}
```

Behavior:

- Claims due `AVAILABLE`, due `PENDING`, and due `RETRY_WAIT` jobs.
- Reclaims `LEASED` jobs whose `leaseExpiresAt` is in the past.
- Uses database row locking with `FOR UPDATE SKIP LOCKED`.
- Orders work by `priority DESC`, then `createdAt`.
- Ownership is verified by `workerId`, and heartbeat/ack calls also require
  the lease to still be active.
- Transitions each claimed job to `LEASED`.
- Increments `attemptCount` and creates an execution history row.
- Current heartbeat, success, and failure calls validate `workerId` ownership
  and reject expired leases.

### POST /api/worker/jobs/{job_id}/heartbeat

Extend the current lease if the caller is still the lease owner.

Request:

```json
{
  "workerId": "worker-1",
  "extendBySeconds": 30
}
```

Response:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "leaseExpiresAt": "2026-05-05T14:35:30Z"
}
```

Errors:

- `400` for invalid job id
- `404` for missing job
- `409` if the job is not leased, the caller is not the lease owner, or the
  lease has expired

### POST /api/worker/jobs/{job_id}/success

Mark a leased job as succeeded.

Request:

```json
{
  "workerId": "worker-1"
}
```

Response:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "SUCCEEDED",
  "completedAt": "2026-05-05T14:35:10Z"
}
```

The job must be `LEASED`, the lease must belong to `workerId`, and the state
transition must still be legal. If the lease has expired, the request returns
`409`.

V1 records the success status and completion timestamp, but does not persist
worker result payloads.

### POST /api/worker/jobs/{job_id}/failure

Record a worker failure.

Request:

```json
{
  "workerId": "worker-1",
  "failureType": "TRANSIENT",
  "errorCode": "SMTP_TIMEOUT",
  "errorMessage": "Timed out waiting for provider response"
}
```

Response for a retryable failure:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "RETRY_WAIT",
  "attemptCount": 1,
  "nextRunAt": "2026-05-05T14:35:20Z"
}
```

Response for a permanent or exhausted failure:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "DEAD_LETTERED",
  "attemptCount": 3,
  "nextRunAt": null
}
```

Behavior:

- `TRANSIENT` failures retry while attempts remain.
- `PERMANENT` failures move directly to `DEAD_LETTERED`.
- Exhausted attempts move to `DEAD_LETTERED` even for transient failures.
- Retry delay uses jittered exponential backoff.
- Execution history records result status, error details, and retry time.

## Inspection and Admin Endpoints

### GET /api/jobs/{job_id}

Return a single job with metadata, current status, error details, and execution
history.

Response fields include:

- `jobId`, `queueName`, `jobType`, `status`
- `payload`, `priority`, `attemptCount`, `maxAttempts`
- `runAt`, `createdAt`, `completedAt`
- `lastErrorCode`, `lastErrorMessage`, `dlqReason`, `idempotencyKey`
- `executionHistory`

### GET /api/jobs

List jobs with optional filtering.

Query parameters:

- `queueName`: optional queue filter
- `status`: optional status filter
- `limit`: optional page size, default `100`
- `offset`: optional offset, default `0`

Valid statuses:

- `PENDING`
- `AVAILABLE`
- `LEASED`
- `SUCCEEDED`
- `RETRY_WAIT`
- `DEAD_LETTERED`

### GET /api/dlq

List jobs currently marked `DEAD_LETTERED`.

Query parameters:

- `limit`: optional page size, default `100`
- `offset`: optional offset, default `0`

### POST /api/dlq/jobs/{job_id}/requeue

Move a dead-lettered job back to `AVAILABLE` for reprocessing.

Response:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "AVAILABLE",
  "runAt": "2026-05-05T14:40:00Z",
  "attemptCount": 0
}
```

Behavior:

- Only `DEAD_LETTERED` jobs can be requeued.
- The original job id and payload are retained.
- The original `runAt` value is retained, so a requeued job is claimable immediately only if that timestamp is already due.
- `attemptCount` is reset to `0`.
- Lease fields, completion time, DLQ reason, and last error fields are cleared.

### GET /api/queues/{queue_name}/metrics

Return queue-level counts and oldest available age.

Response:

```json
{
  "queueName": "emails",
  "totalJobs": 10,
  "availableJobs": 3,
  "pendingJobs": 1,
  "leasedJobs": 2,
  "succeededJobs": 2,
  "retryWaitJobs": 1,
  "deadLetteredJobs": 1,
  "oldestAvailableAgeSeconds": 42
}
```
