# Idempotency Guide

## Why It Exists

Network retries and duplicated client submissions should not create duplicated side effects.

## Model

Clients may provide an `idempotency_key` on enqueue.

Server behavior:

1. Normalize and hash request payload.
2. Look up existing job by queue + idempotency key.
3. Apply one of two outcomes:

- Key exists and hash matches: return prior job (`deduplicated=true`).
- Key exists and hash differs: return `409 Conflict`.

Otherwise, create a new job.

## Example

```powershell
$body = @{
    queue_name = "emails"
    job_type = "send_email"
    payload = @{ to = "user@example.com" }
    idempotency_key = "send-email-123"
} | ConvertTo-Json

curl -X POST http://localhost:8000/api/jobs -Body $body
```

Retrying the same key and payload returns the same job identity rather than creating another record.
