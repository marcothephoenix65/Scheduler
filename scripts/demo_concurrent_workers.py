from __future__ import annotations

import argparse
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlencode

from demo_common import (
    DEFAULT_BASE_URL,
    DemoError,
    claim_jobs,
    enqueue_job,
    mark_success,
    request_json,
    require,
)


def main() -> int:
    args = parse_demo_args()
    queue_name = f"demo-concurrent-{uuid.uuid4().hex[:8]}"

    print(f"Base URL: {args.base_url}")
    print(f"Queue: {queue_name}")
    print(f"Jobs: {args.jobs}; workers: {args.workers}")

    job_ids = [
        enqueue_job(
            args.base_url,
            queue_name=queue_name,
            job_type="demo.concurrent",
            payload={"scenario": "concurrent-workers", "index": index},
            max_attempts=1,
        )["jobId"]
        for index in range(args.jobs)
    ]
    print(f"Enqueued {len(job_ids)} jobs.")

    completed: list[str] = []
    claimed_counts: dict[str, int] = {}
    errors: list[str] = []
    lock = threading.Lock()

    def worker_loop(worker_index: int) -> None:
        worker_id = f"demo-concurrent-worker-{worker_index}"
        idle_claims = 0
        try:
            while True:
                claim_body = claim_jobs(
                    args.base_url,
                    worker_id=worker_id,
                    queue_name=queue_name,
                    limit=args.claim_limit,
                )
                if claim_body["totalClaimed"] == 0:
                    idle_claims += 1
                    with lock:
                        all_done = len(completed) >= args.jobs
                    if all_done or idle_claims >= 100:
                        return
                    time.sleep(0.05)
                    continue

                idle_claims = 0

                for claimed in claim_body["claimedJobs"]:
                    job_id = claimed["jobId"]
                    with lock:
                        claimed_counts[job_id] = claimed_counts.get(job_id, 0) + 1
                        if claimed_counts[job_id] > 1:
                            errors.append(f"double-claim detected for {job_id}")

                    mark_success(args.base_url, job_id=job_id, worker_id=worker_id)

                    with lock:
                        completed.append(job_id)
        except Exception as exc:
            with lock:
                errors.append(f"{worker_id}: {exc}")

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        list(executor.map(worker_loop, range(args.workers)))

    if errors:
        raise DemoError("; ".join(errors))

    expected_ids = set(job_ids)
    completed_ids = set(completed)
    duplicate_claims = [
        job_id for job_id, count in claimed_counts.items() if count != 1
    ]

    require(len(completed) == args.jobs, f"completed {len(completed)} of {args.jobs}")
    require(completed_ids == expected_ids, "completed job IDs do not match enqueued IDs")
    require(not duplicate_claims, f"unexpected claim counts: {duplicate_claims}")

    listed_jobs = list_jobs(args.base_url, queue_name, args.jobs)
    require(listed_jobs["total"] == args.jobs, "job list total did not match")
    non_terminal = [
        job for job in listed_jobs["jobs"] if job["status"] != "SUCCEEDED"
    ]
    require(not non_terminal, f"non-terminal jobs remain: {non_terminal[:5]}")

    print("No double-claims detected.")
    print("All jobs reached SUCCEEDED.")
    print("demo_concurrent_workers: PASS")
    return 0


def parse_demo_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Demo many workers processing many jobs without double-claims."
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("SCHEDULER_API_URL", DEFAULT_BASE_URL),
        help=f"Scheduler API base URL. Default: {DEFAULT_BASE_URL}",
    )
    parser.add_argument("--jobs", type=int, default=100, help="Number of jobs.")
    parser.add_argument("--workers", type=int, default=10, help="Number of workers.")
    parser.add_argument(
        "--claim-limit",
        type=int,
        default=1,
        help="Jobs each worker tries to claim per request.",
    )
    args = parser.parse_args()
    if args.jobs < 1:
        raise DemoError("--jobs must be >= 1")
    if args.workers < 1:
        raise DemoError("--workers must be >= 1")
    if args.claim_limit < 1:
        raise DemoError("--claim-limit must be >= 1")
    return args


def list_jobs(base_url: str, queue_name: str, limit: int) -> dict[str, Any]:
    query = urlencode({"queueName": queue_name, "limit": limit})
    _, body = request_json(base_url, "GET", f"/api/jobs?{query}")
    return body


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoError as exc:
        print(f"demo_concurrent_workers: FAIL: {exc}")
        raise SystemExit(1) from exc
