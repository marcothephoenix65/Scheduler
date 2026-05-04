"""Idempotency helpers for request deduplication."""

import hashlib
import json
from typing import Any


def compute_request_hash(payload: dict) -> str:
    """Compute deterministic SHA256 hash of a payload.

    Uses json.dumps with sort_keys=True to ensure consistent hashing
    across equivalent JSON structures.

    Args:
        payload: The payload dict to hash.

    Returns:
        Hex string of SHA256 hash.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
