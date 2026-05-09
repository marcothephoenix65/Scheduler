from __future__ import annotations

import uuid

from demo_common import (
    DemoError,
    claim_exactly_one,
    enqueue_job,
    get_job_detail,
    mark_success,
    parse_args,
    request_json,
    require,
    wait_until,
)


def main() -> int:
    args = parse_args(
        "Demo worker crash recovery through lease expiry and stale ack rejection."
    )
    queue_name = f"demo-crash-{uuid.uuid4().hex[:8]}"

    print(f"Base URL: {args.base_url}")
    print(f"Queue: {queue_name}")

    job = enqueue_job(
        args.base_url,
        queue_name=queue_name,
        job_type="demo.crash-recovery",
        payload={"scenario": "lease-expiry-reclaim-stale-ack"},
        max_attempts=3,
    )
    job_id = job["jobId"]
    print(f"Enqueued: {job_id}")

    first_claim = claim_exactly_one(
        args.base_url,
        worker_id="demo-crashed-worker",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    require(first_claim["attemptNumber"] == 1, "first claim should be attempt 1")
    print("Worker demo-crashed-worker claimed the job and then stopped acking.")

    wait_until(first_claim["leaseExpiresAt"], "lease expiry")

    second_claim = claim_exactly_one(
        args.base_url,
        worker_id="demo-recovery-worker",
        queue_name=queue_name,
        expected_job_id=job_id,
    )
    require(second_claim["attemptNumber"] == 2, "reclaim should be attempt 2")
    print("Worker demo-recovery-worker reclaimed the expired job.")

    stale_status, stale_body = request_json(
        args.base_url,
        "POST",
        f"/api/worker/jobs/{job_id}/success",
        {"workerId": "demo-crashed-worker"},
        expected_statuses=(409,),
    )
    require(stale_status == 409, "stale worker ack should be rejected")
    require(
        stale_body["detail"] == "not lease owner",
        f"unexpected stale ack rejection: {stale_body}",
    )
    print("Old worker success ack was rejected.")

    success = mark_success(
        args.base_url, job_id=job_id, worker_id="demo-recovery-worker"
    )
    require(success["status"] == "SUCCEEDED", "recovery worker did not succeed")

    detail = get_job_detail(args.base_url, job_id)
    require(detail["status"] == "SUCCEEDED", "final job detail is not SUCCEEDED")
    require(detail["attemptCount"] == 2, "job should have exactly two attempts")
    require(
        [row["workerId"] for row in detail["executionHistory"]]
        == ["demo-crashed-worker", "demo-recovery-worker"],
        "execution history did not record crash and recovery workers",
    )

    print("demo_crash_recovery: PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoError as exc:
        print(f"demo_crash_recovery: FAIL: {exc}")
        raise SystemExit(1) from exc
