# API Reference

## Health

### GET /health

Returns service health.

Response:

```json
{"status":"ok"}
```

## Observability

### GET /metrics

Returns Prometheus exposition format for runtime counters, gauges, and histograms.

Useful metric families include:

- `scheduler_jobs_enqueued_total`
- `scheduler_duplicate_enqueue_hits_total`
- `scheduler_jobs_claimed_total`
- `scheduler_jobs_succeeded_total`
- `scheduler_jobs_failed_total`
- `scheduler_jobs_dead_lettered_total`
- `scheduler_queue_job_depth`
- `scheduler_queue_oldest_available_job_age_seconds`
- `scheduler_enqueue_latency_seconds`
- `scheduler_claim_latency_seconds`
- `scheduler_job_end_to_end_latency_seconds`

## Producer Endpoints

### POST /api/jobs

Enqueue a job with optional scheduling and idempotency.

Request example:

```json
{
  "queue_name": "emails",
  "job_type": "send_email",
  "payload": {
    "to": "user@example.com",
    "subject": "Welcome"
  },
  "run_at": "2024-05-05T14:30:00Z",
  "priority": 10,
  "max_attempts": 3,
  "idempotency_key": "email-user-123"
}
```

Field names use camelCase in JSON. The request body accepts:

- `queueName` required
- `jobType` required
- `payload` required JSON object
- `runAt` optional ISO timestamp
- `priority` optional integer, default `0`
- `maxAttempts` required integer greater than or equal to `1`
- `idempotencyKey` optional string

Success response (200):

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "AVAILABLE",
  "runAt": "2024-05-05T14:30:00Z",
  "deduplicated": false
}
```

Conflict response (409):

```json
{
  "detail": "Idempotency key conflict",
  "errorCode": "IDEMPOTENCY_CONFLICT",
  "idempotencyKey": "email-user-123"
}
```

Behavior summary:

- Same idempotency key + same payload hash: return existing job with `deduplicated=true`
- Same idempotency key + different payload hash: return 409
- `run_at` omitted or in the past: initial status `AVAILABLE`
- `run_at` in the future: initial status `PENDING`

### GET /api/jobs/{job_id}

Return a single job with execution history, retry metadata, and DLQ details.

Useful fields in the response:

- `jobId`, `queueName`, `jobType`, `status`
- `payload`, `priority`, `attemptCount`, `maxAttempts`
- `runAt`, `createdAt`, `completedAt`
- `lastErrorCode`, `lastErrorMessage`, `dlqReason`, `idempotencyKey`
- `executionHistory` ordered by attempt number

### GET /api/jobs

List jobs with optional filtering.

Query parameters:

- `queueName` optional queue filter
- `status` optional status filter
- `limit` optional page size, default `100`
- `offset` optional offset, default `0`

### GET /api/dlq

List jobs currently marked `DEAD_LETTERED`.

### GET /api/queues/{queue_name}/metrics

Return queue-level counts and oldest available age.

## Worker Endpoints

### POST /api/worker/claim

Claim jobs for processing.

Request example:

```json
{
  "workerId": "worker-1",
  "queueNames": ["emails", "webhooks"],
  "limit": 10
}
```

Response example:

```json
{
  "claimed_jobs": [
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
      "leaseToken": "uuid-token-here",
      "leaseExpiresAt": "2024-05-05T14:35:00Z"
    }
  ],
  "totalClaimed": 1
}
```

Behavior summary:

- Claims `AVAILABLE`, due `PENDING`, and due `RETRY_WAIT` jobs
- Can reclaim `LEASED` jobs with expired leases
- Transitions jobs atomically to `LEASED`
- Creates execution history for each claim
- Returns lease data required by worker lifecycle calls

### POST /api/worker/jobs/{job_id}/heartbeat

Extend the current lease if the caller is still the lease owner.

Request example:

```json
{
  "workerId": "worker-1",
  "extendBySeconds": 30
}
```

### POST /api/worker/jobs/{job_id}/success

Mark the leased job as succeeded.

Request example:

```json
{
  "workerId": "worker-1",
  "resultMetadata": {
    "provider": "smtp",
    "messageId": "abc-123"
  }
}
```

### POST /api/worker/jobs/{job_id}/failure

Mark the leased job as failed.

Request example:

```json
{
  "workerId": "worker-1",
  "failureType": "TRANSIENT",
  "errorCode": "SMTP_TIMEOUT",
  "errorMessage": "Timed out waiting for provider response"
}
```

Behavior summary:

- `TRANSIENT` failures with attempts left move the job to `RETRY_WAIT`
- `PERMANENT` failures or exhausted attempts move the job to `DEAD_LETTERED`
- Only the current lease owner can heartbeat or acknowledge completion

## Admin Endpoints

### POST /api/dlq/jobs/{job_id}/requeue

Move a dead-lettered job back to `AVAILABLE` for reprocessing.

Behavior summary:

- Only `DEAD_LETTERED` jobs can be requeued
- The job keeps its original payload and identity
- Attempt count is reset and the job becomes eligible again

## Interactive Docs

When the app is running:

- `/docs` (Swagger UI)
- `/redoc` (ReDoc)
