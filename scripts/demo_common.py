from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib import error, request


DEFAULT_BASE_URL = "http://127.0.0.1:8000"


class DemoError(RuntimeError):
    """Raised when a demo invariant fails."""


def _maybe_load_env_file() -> None:
    """Load a simple `.env` file from the repo root or CWD into os.environ.

    This is intentionally tiny: it parses KEY=VALUE lines, ignores comments,
    and does not overwrite already-set environment variables.
    """
    candidates = [
        os.path.join(os.getcwd(), ".env"),
        os.path.join(os.path.dirname(__file__), "..", ".env"),
    ]

    for path in candidates:
        try:
            full = os.path.abspath(path)
            if not os.path.exists(full):
                continue
            with open(full, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
            return
        except Exception:
            # Best-effort only; don't fail demos for unreadable files
            return


# Try to load .env so demos work when run directly from repo root.
_maybe_load_env_file()


def parse_args(description: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("SCHEDULER_API_URL", DEFAULT_BASE_URL),
        help=f"Scheduler API base URL. Default: {DEFAULT_BASE_URL}",
    )
    return parser.parse_args()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise DemoError(message)


def request_json(
    base_url: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    expected_statuses: tuple[int, ...] = (200,),
) -> tuple[int, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    # Optional API/admin key headers for local secured environments
    # Support both scheduler-specific and generic env var names
    api_key = os.environ.get("SCHEDULER_API_KEY") or os.environ.get("API_KEY")
    admin_key = (
        os.environ.get("SCHEDULER_ADMIN_API_KEY") or os.environ.get(
            "ADMIN_API_KEY")
    )
    if api_key:
        headers["X-API-Key"] = api_key
    if admin_key:
        headers["X-Admin-Api-Key"] = admin_key

    http_request = request.Request(
        url, data=payload, headers=headers, method=method)

    try:
        with request.urlopen(http_request, timeout=15) as response:
            status_code = response.status
            raw_body = response.read()
    except error.HTTPError as exc:
        status_code = exc.code
        raw_body = exc.read()
    except error.URLError as exc:
        raise DemoError(
            f"{method} {path} could not connect to {url}: {exc}") from exc

    parsed_body = _parse_body(raw_body)
    if status_code not in expected_statuses:
        raise DemoError(
            f"{method} {path} returned {status_code}, expected "
            f"{expected_statuses}: {parsed_body}"
        )

    return status_code, parsed_body


def enqueue_job(
    base_url: str,
    *,
    queue_name: str,
    job_type: str,
    payload: dict[str, Any],
    max_attempts: int = 3,
) -> dict[str, Any]:
    _, body = request_json(
        base_url,
        "POST",
        "/api/jobs",
        {
            "queueName": queue_name,
            "jobType": job_type,
            "payload": payload,
            "maxAttempts": max_attempts,
        },
    )
    return body


def claim_jobs(
    base_url: str,
    *,
    worker_id: str,
    queue_name: str,
    limit: int = 1,
) -> dict[str, Any]:
    _, body = request_json(
        base_url,
        "POST",
        "/api/worker/claim",
        {"workerId": worker_id, "queueNames": [queue_name], "limit": limit},
    )
    return body


def claim_exactly_one(
    base_url: str,
    *,
    worker_id: str,
    queue_name: str,
    expected_job_id: str,
) -> dict[str, Any]:
    body = claim_jobs(base_url, worker_id=worker_id, queue_name=queue_name)
    require(
        body["totalClaimed"] == 1,
        f"{worker_id} expected one claim, got {body['totalClaimed']}",
    )
    claimed = body["claimedJobs"][0]
    require(
        claimed["jobId"] == expected_job_id,
        f"{worker_id} claimed {claimed['jobId']}, expected {expected_job_id}",
    )
    return claimed


def mark_success(base_url: str, *, job_id: str, worker_id: str) -> dict[str, Any]:
    _, body = request_json(
        base_url,
        "POST",
        f"/api/worker/jobs/{job_id}/success",
        {"workerId": worker_id},
    )
    return body


def mark_failure(
    base_url: str,
    *,
    job_id: str,
    worker_id: str,
    failure_type: str,
    error_code: str,
    error_message: str,
) -> dict[str, Any]:
    _, body = request_json(
        base_url,
        "POST",
        f"/api/worker/jobs/{job_id}/failure",
        {
            "workerId": worker_id,
            "failureType": failure_type,
            "errorCode": error_code,
            "errorMessage": error_message,
        },
    )
    return body


def get_job_detail(base_url: str, job_id: str) -> dict[str, Any]:
    _, body = request_json(base_url, "GET", f"/api/jobs/{job_id}")
    return body


def wait_until(timestamp: str, reason: str, *, max_wait_seconds: int = 180) -> None:
    target = parse_timestamp(timestamp)
    announced = False

    while True:
        now = datetime.now(timezone.utc)
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            break
        if remaining > max_wait_seconds:
            raise DemoError(
                f"Refusing to wait {remaining:.1f}s for {reason}; "
                f"max wait is {max_wait_seconds}s"
            )
        if not announced:
            print(f"Waiting {remaining:.1f}s for {reason}...")
            announced = True
        time.sleep(min(remaining, 5.0))

    time.sleep(0.25)


def parse_timestamp(value: str) -> datetime:
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_body(raw_body: bytes) -> Any:
    if not raw_body:
        return None

    text = raw_body.decode("utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text
