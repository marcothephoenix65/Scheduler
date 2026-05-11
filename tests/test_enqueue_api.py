"""Integration tests for the enqueue API (`POST /api/jobs`)."""

from datetime import datetime, timedelta, timezone
import threading

from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)
THREAD_START_TIMEOUT_SECONDS = 15
THREAD_JOIN_TIMEOUT_SECONDS = 10


def make_payload(i=1):
    return {"task": f"do_work_{i}", "value": i}


def test_enqueue_immediate_becomes_available(db_session):
    data = {
        "queueName": "emails",
        "jobType": "send_email",
        "payload": make_payload(1),
        "maxAttempts": 3,
    }
    resp = client.post("/api/jobs", json=data)
    assert resp.status_code == 200
    body = resp.json()
    assert body["deduplicated"] is False
    assert body["status"] == "AVAILABLE"


def test_enqueue_future_becomes_pending(db_session):
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    data = {
        "queueName": "emails",
        "jobType": "send_email",
        "payload": make_payload(2),
        "runAt": future.isoformat(),
        "maxAttempts": 3,
    }
    resp = client.post("/api/jobs", json=data)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "PENDING"


def test_idempotency_same_key_same_payload_dedupes(db_session):
    key = "order-1"
    base = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": {"orderId": 1, "amount": 100},
        "maxAttempts": 2,
        "idempotencyKey": key,
    }

    r1 = client.post("/api/jobs", json=base)
    assert r1.status_code == 200
    b1 = r1.json()

    r2 = client.post("/api/jobs", json=base)
    assert r2.status_code == 200
    b2 = r2.json()

    assert b1["jobId"] == b2["jobId"]
    assert b2["deduplicated"] is True


def test_idempotency_same_key_different_payload_conflicts(db_session):
    key = "order-2"
    base = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": {"orderId": 2, "amount": 100},
        "maxAttempts": 2,
        "idempotencyKey": key,
    }
    alt = base.copy()
    alt["payload"] = {"orderId": 2, "amount": 200}

    r1 = client.post("/api/jobs", json=base)
    assert r1.status_code == 200

    r2 = client.post("/api/jobs", json=alt)
    assert r2.status_code == 409
    body = r2.json()
    # Conflict body should include the idempotency key and error code
    assert body.get("errorCode") == "IDEMPOTENCY_CONFLICT"
    assert body.get("idempotencyKey") == key


def test_concurrent_same_key_inserts_result_in_single_job(db_session):
    key = "concurrent-1"
    payload = {"orderId": 99, "amount": 500}
    data = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": payload,
        "maxAttempts": 2,
        "idempotencyKey": key,
    }

    results = []
    errors = []
    lock = threading.Lock()
    start_barrier = threading.Barrier(2)

    def do_post():
        try:
            start_barrier.wait(timeout=THREAD_START_TIMEOUT_SECONDS)
            with TestClient(app) as thread_client:
                response = thread_client.post("/api/jobs", json=data)
            with lock:
                results.append(response)
        except Exception as exc:
            with lock:
                errors.append(str(exc))

    threads = [
        threading.Thread(target=do_post, name=f"enqueue-worker-{index}")
        for index in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=THREAD_JOIN_TIMEOUT_SECONDS)

    assert [thread.name for thread in threads if thread.is_alive()] == []
    assert errors == []
    assert len(results) == 2

    successes = [r for r in results if r.status_code == 200]
    assert len(successes) == 2
    job_ids = {s.json()["jobId"] for s in successes}
    assert len(job_ids) == 1


def test_integrity_error_without_idempotency_reraises(monkeypatch, db_session):
    # Patch the SessionLocal used by the API to return a session whose commit
    # raises IntegrityError, simulating unexpected DB integrity failure when
    # no idempotency_key is provided (should re-raise and become 500).
    import app.api.jobs as jobs_module
    orig_SessionLocal = jobs_module.SessionLocal

    def fake_SessionLocal():
        s = orig_SessionLocal()

        def bad_commit():
            from sqlalchemy.exc import IntegrityError

            raise IntegrityError("simulated", params=None, orig=None)

        s.commit = bad_commit
        return s

    monkeypatch.setattr(jobs_module, "SessionLocal", fake_SessionLocal)

    data = {
        "queueName": "broken",
        "jobType": "fail_insert",
        "payload": {"x": 1},
        "maxAttempts": 1,
    }

    resp = client.post("/api/jobs", json=data)
    assert resp.status_code == 500


def test_integrity_error_with_idempotency_returns_existing(monkeypatch, db_session):
    """Simulate commit IntegrityError where an existing job was inserted concurrently.

    The API should catch IntegrityError, query the existing job, and return
    the existing job when the request_hash matches (deduplicated=True).
    """
    import uuid
    from types import SimpleNamespace
    from app.api import jobs as jobs_module
    from app.models import JobStatus
    from app.core.idempotency import compute_request_hash
    from sqlalchemy.exc import IntegrityError

    payload = {"orderId": 500, "amount": 750}
    key = "concurrent-commit"

    # Build a fake existing job object the fallback query will return.
    existing = SimpleNamespace()
    existing.job_id = uuid.uuid4()
    existing.status = JobStatus.AVAILABLE
    existing.run_at = datetime.now(timezone.utc)
    # The API computes the hash using the canonical enqueue request fields
    existing.request_hash = compute_request_hash(
        payload,
        queue_name="payments",
        job_type="charge",
        run_at=None,
        priority=0,
        max_attempts=3,
    )

    class FakeQuery:
        def filter_by(self, **kwargs):
            return self

        def one_or_none(self):
            # Initial check should not find the row (simulate race)
            return None

        def one(self):
            # Fallback should find the existing row inserted concurrently
            return existing

    class FakeSession:
        def query(self, *args, **kwargs):
            return FakeQuery()

        def add(self, obj):
            pass

        def commit(self):
            # Simulate integrity error on commit
            raise IntegrityError("simulated", params=None, orig=None)

        def refresh(self, obj):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(jobs_module, "SessionLocal", lambda: FakeSession())

    data = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": payload,
        "maxAttempts": 3,
        "idempotencyKey": key,
    }

    resp = client.post("/api/jobs", json=data)
    assert resp.status_code == 200
    body = resp.json()
    assert body["deduplicated"] is True


def test_integrity_error_with_idempotency_conflict(monkeypatch, db_session):
    """Simulate commit IntegrityError where an existing job was inserted concurrently
    but with a different request_hash; the API should return 409 conflict."""
    from types import SimpleNamespace
    from app.api import jobs as jobs_module
    from sqlalchemy.exc import IntegrityError

    payload = {"orderId": 501, "amount": 800}
    key = "concurrent-conflict"

    # Build a fake existing job object with a different request_hash
    existing = SimpleNamespace()
    existing.job_id = "00000000-0000-0000-0000-000000000000"
    existing.status = SimpleNamespace(value="AVAILABLE")
    existing.run_at = datetime.now(timezone.utc)
    existing.request_hash = "different-hash"

    class FakeQuery:
        def filter_by(self, **kwargs):
            return self

        def one_or_none(self):
            return None

        def one(self):
            return existing

    class FakeSession:
        def query(self, *args, **kwargs):
            return FakeQuery()

        def add(self, obj):
            pass

        def commit(self):
            raise IntegrityError("simulated", params=None, orig=None)

        def refresh(self, obj):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(jobs_module, "SessionLocal", lambda: FakeSession())

    data = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": payload,
        "maxAttempts": 3,
        "idempotencyKey": key,
    }

    resp = client.post("/api/jobs", json=data)
    assert resp.status_code == 409
    body = resp.json()
    assert body.get("errorCode") == "IDEMPOTENCY_CONFLICT"


def test_idempotency_same_key_across_different_queues_allowed(db_session):
    """Using the same idempotency key on different queues should be allowed
    because uniqueness is scoped to `(queue_name, idempotency_key)`.
    """
    key = "cross-queue-1"
    payload = {"orderId": 77, "amount": 250}

    data_payments = {
        "queueName": "payments",
        "jobType": "charge",
        "payload": payload,
        "maxAttempts": 2,
        "idempotencyKey": key,
    }

    data_emails = {
        "queueName": "emails",
        "jobType": "notify",
        "payload": payload,
        "maxAttempts": 2,
        "idempotencyKey": key,
    }

    r1 = client.post("/api/jobs", json=data_payments)
    assert r1.status_code == 200
    b1 = r1.json()

    r2 = client.post("/api/jobs", json=data_emails)
    assert r2.status_code == 200
    b2 = r2.json()

    # Should be two separate jobs (different queues), not deduplicated
    assert b1["jobId"] != b2["jobId"]
    assert b2["deduplicated"] is False
