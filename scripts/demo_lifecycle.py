from __future__ import annotations

import uuid

from demo_common import (
    DemoError,
    claim_exactly_one,
    claim_jobs,
    enqueue_job,
    get_job_detail,
    mark_failure,
    mark_success,
    parse_args,
    require,
    wait_until,
)


def main() -> int:
    args = parse_args(
        "Demo enqueue -> claim -> success, retry -> success, and permanent DLQ."
    )
    queue_name = f"demo-lifecycle-{uuid.uuid4().hex[:8]}"

    print(f"Base URL: {args.base_url}")
    print(f"Queue: {queue_name}")

    happy_path(args.base_url, queue_name)
    retry_path(args.base_url, queue_name)
    dead_letter_path(args.base_url, queue_name)

    print("demo_lifecycle: PASS")
    return 0


def happy_path(base_url: str, queue_name: str) -> None:
    job = enqueue_job(
        base_url,
        queue_name=queue_name,
        job_type="demo.success",
        payload={"scenario": "enqueue-claim-success"},
    )
    job_id = job["jobId"]

    claim_exactly_one(
        base_url,
        worker_id="demo-lifecycle-success",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    success = mark_success(
        base_url, job_id=job_id, worker_id="demo-lifecycle-success"
    )
    require(success["status"] == "SUCCEEDED", "happy path did not succeed")

    detail = get_job_detail(base_url, job_id)
    require(detail["status"] == "SUCCEEDED", "happy path detail is not SUCCEEDED")
    require(detail["attemptCount"] == 1, "happy path should finish in one attempt")
    print(f"1. enqueue -> claim -> success: {job_id}")


def retry_path(base_url: str, queue_name: str) -> None:
    job = enqueue_job(
        base_url,
        queue_name=queue_name,
        job_type="demo.retry",
        payload={"scenario": "transient-retry-then-success"},
        max_attempts=3,
    )
    job_id = job["jobId"]

    claim_exactly_one(
        base_url,
        worker_id="demo-lifecycle-retry-1",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    failure = mark_failure(
        base_url,
        job_id=job_id,
        worker_id="demo-lifecycle-retry-1",
        failure_type="TRANSIENT",
        error_code="DEMO_TRANSIENT",
        error_message="Intentional transient demo failure",
    )
    require(failure["status"] == "RETRY_WAIT", "transient failure did not retry")
    require(failure["nextRunAt"] is not None, "retry did not return nextRunAt")

    empty_claim = claim_jobs(
        base_url,
        worker_id="demo-lifecycle-retry-too-early",
        queue_name=queue_name,
    )
    require(
        empty_claim["totalClaimed"] == 0,
        "retry job was claimable before nextRunAt",
    )

    wait_until(failure["nextRunAt"], "retry backoff")
    claimed = claim_exactly_one(
        base_url,
        worker_id="demo-lifecycle-retry-2",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    require(claimed["attemptNumber"] == 2, "retry claim should be attempt 2")

    success = mark_success(
        base_url, job_id=job_id, worker_id="demo-lifecycle-retry-2"
    )
    require(success["status"] == "SUCCEEDED", "retry path did not succeed")

    detail = get_job_detail(base_url, job_id)
    history_statuses = [
        attempt["resultStatus"] for attempt in detail["executionHistory"]
    ]
    require(detail["attemptCount"] == 2, "retry path should finish in two attempts")
    require(
        history_statuses == ["RETRY_WAIT", "SUCCEEDED"],
        f"unexpected retry history: {history_statuses}",
    )
    print(f"2. enqueue -> claim -> transient failure -> retry -> success: {job_id}")


def dead_letter_path(base_url: str, queue_name: str) -> None:
    job = enqueue_job(
        base_url,
        queue_name=queue_name,
        job_type="demo.permanent-failure",
        payload={"scenario": "permanent-failure-dlq"},
        max_attempts=3,
    )
    job_id = job["jobId"]

    claim_exactly_one(
        base_url,
        worker_id="demo-lifecycle-dlq",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    failure = mark_failure(
        base_url,
        job_id=job_id,
        worker_id="demo-lifecycle-dlq",
        failure_type="PERMANENT",
        error_code="DEMO_PERMANENT",
        error_message="Intentional permanent demo failure",
    )
    require(failure["status"] == "DEAD_LETTERED", "permanent failure missed DLQ")

    detail = get_job_detail(base_url, job_id)
    require(detail["status"] == "DEAD_LETTERED", "DLQ detail is not DEAD_LETTERED")
    require(detail["dlqReason"] == "DEMO_PERMANENT", "DLQ reason was not recorded")
    print(f"3. enqueue -> claim -> permanent failure -> DLQ: {job_id}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoError as exc:
        print(f"demo_lifecycle: FAIL: {exc}")
        raise SystemExit(1) from exc
