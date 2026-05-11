"""Idempotency helpers for request deduplication."""

import hashlib
import json
from datetime import datetime
from typing import Any


def _as_iso(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.isoformat()
    return val


def compute_request_hash(
    payload: dict | None = None,
    *,
    queue_name: str | None = None,
    job_type: str | None = None,
    run_at: Any = None,
    priority: int | None = None,
    max_attempts: int | None = None,
) -> str:
    """Compute deterministic SHA256 hash for an enqueue request.

    Backwards-compatible: when only `payload` is passed, hashes the payload
    (legacy behavior). When any of the semantic fields are provided, the
    function hashes a canonical representation of the enqueue request that
    includes `queueName`, `jobType`, `payload`, `runAt`, `priority`, and
    `maxAttempts`.

    This prevents different enqueue parameters with identical payloads from
    being treated as identical idempotent requests.
    """
    # If no semantic fields are provided, keep legacy behavior: hash payload
    semantic_fields = any(
        x is not None for x in (queue_name, job_type, run_at, priority, max_attempts)
    )

    if not semantic_fields:
        canonical = json.dumps(
            payload or {}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    canonical_obj = {
        "queueName": queue_name,
        "jobType": job_type,
        "payload": payload or {},
        "runAt": _as_iso(run_at),
        "priority": priority,
        "maxAttempts": max_attempts,
    }

    canonical = json.dumps(canonical_obj, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
