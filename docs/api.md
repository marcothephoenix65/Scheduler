# API Reference

## Health

### GET /health

Returns service health.

Response:

```json
{"status":"ok"}
```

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

Success response (200):

```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "AVAILABLE",
  "run_at": "2024-05-05T14:30:00Z",
  "deduplicated": false
}
```

Conflict response (409):

```json
{
  "detail": "Idempotency key conflict",
  "idempotency_key": "email-user-123"
}
```

Behavior summary:

- Same idempotency key + same payload hash: return existing job with `deduplicated=true`
- Same idempotency key + different payload hash: return 409
- `run_at` omitted or in the past: initial status `AVAILABLE`
- `run_at` in the future: initial status `PENDING`

## Worker Endpoints

### POST /api/worker/claim

Claim jobs for processing.

Request example:

```json
{
  "worker_id": "worker-1",
  "queue_names": ["emails", "webhooks"],
  "limit": 10
}
```

Response example:

```json
{
  "claimed_jobs": [
    {
      "job_id": "550e8400-e29b-41d4-a716-446655440000",
      "queue_name": "emails",
      "job_type": "send_email",
      "payload": {
        "to": "user@example.com",
        "subject": "Welcome"
      },
      "attempt_number": 1,
      "max_attempts": 3,
      "lease_token": "uuid-token-here",
      "lease_expires_at": "2024-05-05T14:35:00Z"
    }
  ],
  "total_claimed": 1
}
```

Behavior summary:

- Claims `AVAILABLE` jobs whose `run_at` is due
- Can reclaim `LEASED` jobs with expired leases
- Transitions jobs atomically to `LEASED`
- Creates execution history for each claim
- Returns lease data required by worker lifecycle calls

## Interactive Docs

When the app is running:

- `/docs` (Swagger UI)
- `/redoc` (ReDoc)
