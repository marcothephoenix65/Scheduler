from __future__ import annotations

import random
from dataclasses import dataclass

from app.core.config import settings


@dataclass(frozen=True)
class RetryPolicy:
    initial_backoff_seconds: int
    backoff_multiplier: int
    max_backoff_seconds: int


def resolve_retry_policy(queue_name: str, job_type: str) -> RetryPolicy:
    """Resolve retry policy with optional queue/job-type overrides.

    Precedence is: defaults -> queue override -> job type override.
    """

    base = RetryPolicy(
        initial_backoff_seconds=settings.initial_backoff_seconds,
        backoff_multiplier=settings.backoff_multiplier,
        max_backoff_seconds=settings.max_backoff_seconds,
    )

    queue_override = settings.retry_overrides_by_queue.get(queue_name)
    if queue_override:
        base = RetryPolicy(
            initial_backoff_seconds=queue_override.initial_backoff_seconds,
            backoff_multiplier=queue_override.backoff_multiplier,
            max_backoff_seconds=queue_override.max_backoff_seconds,
        )

    type_override = settings.retry_overrides_by_job_type.get(job_type)
    if type_override:
        base = RetryPolicy(
            initial_backoff_seconds=type_override.initial_backoff_seconds,
            backoff_multiplier=type_override.backoff_multiplier,
            max_backoff_seconds=type_override.max_backoff_seconds,
        )

    return base


def compute_next_retry_delay_seconds(
    attempt_number: int,
    policy: RetryPolicy,
) -> int:
    """Compute jittered exponential retry delay in seconds.

    attempt_number is 1-based and corresponds to the failed attempt.
    """

    exponent = max(0, attempt_number - 1)
    raw_delay = min(
        policy.max_backoff_seconds,
        policy.initial_backoff_seconds *
        (policy.backoff_multiplier ** exponent),
    )
    jitter_factor = random.uniform(
        settings.backoff_jitter_min_factor, settings.backoff_jitter_max_factor)
    return max(1, int(raw_delay * jitter_factor))
