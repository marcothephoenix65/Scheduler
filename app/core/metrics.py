from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Job, JobStatus


LATENCY_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2.5,
    5,
    10,
    30,
    60,
)


JOBS_ENQUEUED_TOTAL = Counter(
    "scheduler_jobs_enqueued_total",
    "Jobs accepted by the enqueue API.",
    ["queue_name", "status"],
)
JOBS_DUPLICATE_ENQUEUE_TOTAL = Counter(
    "scheduler_duplicate_enqueue_hits_total",
    "Duplicate enqueue attempts handled via idempotency.",
    ["queue_name", "outcome"],
)
JOBS_CLAIMED_TOTAL = Counter(
    "scheduler_jobs_claimed_total",
    "Jobs claimed by workers.",
    ["queue_name"],
)
LEASE_EXPIRATIONS_TOTAL = Counter(
    "scheduler_lease_expirations_total",
    "Jobs reclaimed after lease expiry.",
    ["queue_name"],
)
JOBS_SUCCEEDED_TOTAL = Counter(
    "scheduler_jobs_succeeded_total",
    "Jobs completed successfully.",
    ["queue_name"],
)
JOBS_FAILED_TOTAL = Counter(
    "scheduler_jobs_failed_total",
    "Jobs that failed before completion.",
    ["queue_name", "failure_type"],
)
JOBS_RETRIED_TOTAL = Counter(
    "scheduler_jobs_retried_total",
    "Jobs scheduled for another attempt after a transient failure.",
    ["queue_name"],
)
JOBS_DEAD_LETTERED_TOTAL = Counter(
    "scheduler_jobs_dead_lettered_total",
    "Jobs moved to the dead-letter queue.",
    ["queue_name", "reason"],
)

ENQUEUE_LATENCY_SECONDS = Histogram(
    "scheduler_enqueue_latency_seconds",
    "End-to-end duration of enqueue requests.",
    buckets=LATENCY_BUCKETS,
)
CLAIM_LATENCY_SECONDS = Histogram(
    "scheduler_claim_latency_seconds",
    "End-to-end duration of claim requests.",
    buckets=LATENCY_BUCKETS,
)
END_TO_END_LATENCY_SECONDS = Histogram(
    "scheduler_job_end_to_end_latency_seconds",
    "Time from enqueue to final success or dead-lettering.",
    ["outcome"],
    buckets=LATENCY_BUCKETS,
)

QUEUE_JOB_DEPTH = Gauge(
    "scheduler_queue_job_depth",
    "Current number of jobs in each status per queue.",
    ["queue_name", "status"],
)
QUEUE_OLDEST_AVAILABLE_AGE_SECONDS = Gauge(
    "scheduler_queue_oldest_available_job_age_seconds",
    "Age of the oldest available job in a queue.",
    ["queue_name"],
)


def refresh_queue_metrics(session: Session, queue_name: str) -> None:
    counts = {status.value: 0 for status in JobStatus}
    rows = (
        session.query(Job.status, func.count(Job.job_id))
        .filter(Job.queue_name == queue_name)
        .group_by(Job.status)
        .all()
    )
    for status, count in rows:
        counts[status.value] = int(count)

    for status in JobStatus:
        QUEUE_JOB_DEPTH.labels(queue_name=queue_name, status=status.value).set(
            counts[status.value]
        )

    oldest_available = (
        session.query(Job.created_at)
        .filter(Job.queue_name == queue_name, Job.status == JobStatus.AVAILABLE)
        .order_by(Job.created_at)
        .first()
    )
    if oldest_available is None:
        QUEUE_OLDEST_AVAILABLE_AGE_SECONDS.labels(queue_name=queue_name).set(0)
        return

    age_seconds = max(
        0.0, (datetime.now(timezone.utc) - oldest_available[0]).total_seconds()
    )
    QUEUE_OLDEST_AVAILABLE_AGE_SECONDS.labels(queue_name=queue_name).set(
        age_seconds
    )


def refresh_queue_metrics_for_jobs(session: Session, queue_names: Iterable[str]) -> None:
    for queue_name in sorted(set(queue_names)):
        refresh_queue_metrics(session, queue_name)


def metric_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
