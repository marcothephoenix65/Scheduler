# API Endpoints Summary

This page summarizes the HTTP API endpoints exposed by the Scheduler service.
For full request/response schemas, see `app/schemas/` and the running OpenAPI
UI (`/docs`). JSON fields use camelCase aliases such as `queueName` and
`workerId`.

When `API_KEY` or `ADMIN_API_KEY` are configured, `/api/*` routes require the matching headers: `X-API-Key` for producer and worker routes, `X-Admin-Api-Key` for admin routes. `/health`, `/ready`, and `/metrics` remain public.

## Public Health and Metrics

- `GET /health` - Basic health check, returns `{"status":"ok"}`.
- `GET /ready` - Readiness check that verifies PostgreSQL is reachable with a
  lightweight `SELECT 1` query.
- `GET /metrics` - Prometheus exposition format. This endpoint is intentionally
  excluded from the OpenAPI schema.

## Producer

- `POST /api/jobs` - Enqueue an immediate or scheduled job. Supports
  `idempotencyKey` to deduplicate retries or detect same-key/different-payload
  conflicts. Returns `jobId`, `status`, `runAt`, and `deduplicated`.

## Worker API

- `POST /api/worker/claim` - Claim available jobs for processing. Request
  includes `workerId`, `queueNames`, and `limit`. Returns claimed jobs with
  `leaseExpiresAt`.
- `POST /api/worker/jobs/{job_id}/heartbeat` - Extend a job lease. Only the
  current lease owner may extend while the lease is valid.
- `POST /api/worker/jobs/{job_id}/success` - Acknowledge successful completion.
  Only the current lease owner may ack while the lease is valid.
- `POST /api/worker/jobs/{job_id}/failure` - Signal failure. Handles transient
  retry scheduling (`RETRY_WAIT`) or moves the job to the DLQ when the failure is
  permanent or attempts are exhausted.

## Inspection and Admin

- `GET /api/jobs/{job_id}` - Detailed job information including execution
  history and error details.
- `GET /api/jobs` - List jobs with optional `queueName` and `status` filters;
  supports `limit` and `offset`.
- `GET /api/queues/{queue_name}/metrics` - Queue-level counts and oldest
  available age.
- `GET /api/dlq` - List dead-lettered jobs.
- `POST /api/dlq/jobs/{job_id}/requeue` - Requeue a dead-lettered job. Resets
  `attemptCount` to 0, sets status to `AVAILABLE`, clears lease and error
  fields, and preserves `runAt` for scheduling.

## Notes

- Endpoints that operate on `job_id` expect a UUID string and return `400` for
  invalid UUIDs.
- State or lease ownership violations return `409`.
- Validation failures use FastAPI's standard `422` response.
- `GET /metrics` is intentionally excluded from the OpenAPI schema but remains
  available for Prometheus scraping.
