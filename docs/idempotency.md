# Idempotency Guide

## Purpose

Network retries and duplicated client submissions should not create duplicated
jobs or duplicated downstream side effects.

Producers can pass `idempotencyKey` when calling `POST /api/jobs`.

If `API_KEY` is configured, include `X-API-Key` on the enqueue request.

## Matching Model

Idempotency keys are scoped by queue:

```text
(queueName, idempotencyKey)
```

The stored request hash is computed from the semantic enqueue request: `queueName`, `jobType`, `payload`, `runAt`, `priority`, and `maxAttempts`. JSON key order inside `payload` does not affect the hash.

Current outcomes:

- Same `queueName`, same `idempotencyKey`, same semantic request hash: return the existing job with `deduplicated=true`.
- Same `queueName`, same `idempotencyKey`, different semantic request hash: return `409 Conflict`.
- No matching idempotency key: create a new job.

Producers should choose idempotency keys that identify one logical job submission. Do not reuse a key for a different job type, payload shape, or scheduling intent.

The duplicate response returns the original job identity, status, and `runAt`
value. A conflicting submission returns `errorCode=IDEMPOTENCY_CONFLICT`.

## Example

```powershell
$body = @{
    queueName = "emails"
    jobType = "send_email"
    payload = @{ to = "user@example.com" }
    maxAttempts = 3
    idempotencyKey = "send-email-123"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod `
    -Method Post `
    -Uri http://127.0.0.1:8000/api/jobs `
    -Body $body `
    -ContentType "application/json"
```

Retrying the same key and payload returns the same job identity:

```json
{
  "jobId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "AVAILABLE",
  "runAt": "2026-05-05T14:30:00Z",
  "deduplicated": true
}
```

Changing the payload while reusing the same queue and idempotency key returns:

```json
{
  "detail": "Idempotency key conflict",
  "errorCode": "IDEMPOTENCY_CONFLICT",
  "idempotencyKey": "send-email-123"
}
```

## Operational Guidance

- Use stable, business-level keys such as `welcome-email:user-123`.
- Keep keys scoped to one queue and one logical operation.
- Treat a `deduplicated=true` response as success.
- Treat `409` as a producer bug or conflicting retry payload.
