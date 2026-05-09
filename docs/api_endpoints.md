# API Endpoints — Summary

This page summarizes the HTTP API endpoints exposed by the Scheduler service. For full request/response schemas, see `app/schemas/` and the running OpenAPI UI (`/docs`). JSON fields use camelCase aliases (e.g. `queueName`, `workerId`).

Public health/metrics

- `GET /health` — basic health check, returns `{"status":"ok"}`.
- `GET /metrics` — Prometheus exposition format (not included in OpenAPI schema).

Producer

- `POST /api/jobs` — Enqueue a job (immediate or scheduled). Supports `idempotencyKey` to deduplicate or detect conflicts. Returns `jobId`, `status`, `runAt`, and `deduplicated`.

Worker API

- `POST /api/worker/claim` — Claim available jobs for processing. Request includes `workerId`, `queueNames`, and `limit`. Returns a list of claimed jobs with `leaseExpiresAt`. Ownership is verified by `workerId`, and expired leases are lazily reclaimed on later claim calls.
- `POST /api/worker/jobs/{job_id}/heartbeat` — Extend a job lease. Only current lease owner may extend while lease valid.
- `POST /api/worker/jobs/{job_id}/success` — Acknowledge successful completion. Only current lease owner may ack while lease valid.
- `POST /api/worker/jobs/{job_id}/failure` — Signal failure. Handles transient retry scheduling (RETRY_WAIT) or moves job to DLQ when permanent or attempts exhausted.

Admin / Inspection

- `GET /api/jobs/{job_id}` — Detailed job information including execution history and error details.
- `GET /api/jobs` — List jobs with optional `queueName` and `status` filters, supports `limit` and `offset`.
- `GET /api/dlq` — List dead-lettered jobs.
- `POST /api/dlq/jobs/{job_id}/requeue` — Requeue a dead-lettered job. Resets `attemptCount` to 0, sets status to `AVAILABLE`, clears lease and error fields, and preserves `runAt` for scheduling.
- `GET /api/queues/{queue_name}/metrics` — Queue-level counts and oldest available age.

Notes

- Endpoints that operate on `job_id` expect a UUID string and will return `400` for invalid UUIDs.
- Many operations perform `SELECT ... FOR UPDATE` to ensure correct concurrent behaviour and will return `409` on invalid state or lease ownership violations.
- `GET /metrics` is intentionally excluded from the OpenAPI schema but remains available for Prometheus scraping.
- For exact input/output models, consult the Pydantic/typing models in `app/schemas/` and the OpenAPI UI.
