"""Tests for idempotency helpers and schemas."""

from datetime import datetime, timezone
from pydantic import ValidationError
import pytest

from app.core.idempotency import compute_request_hash
from app.schemas import EnqueueJobRequest, EnqueueJobResponse, WorkerClaimRequest


class TestComputeRequestHash:
    """Test request hash computation for idempotency detection."""

    def test_same_payload_produces_same_hash(self):
        """Identical payloads should hash to the same value."""
        payload = {"userId": "u_123", "amount": 100}
        hash1 = compute_request_hash(payload)
        hash2 = compute_request_hash(payload)
        assert hash1 == hash2

    def test_different_payload_produces_different_hash(self):
        """Different payloads should hash to different values."""
        payload1 = {"userId": "u_123", "amount": 100}
        payload2 = {"userId": "u_123", "amount": 200}
        hash1 = compute_request_hash(payload1)
        hash2 = compute_request_hash(payload2)
        assert hash1 != hash2

    def test_key_order_ignored(self):
        """Hash should be deterministic regardless of key order."""
        payload1 = {"userId": "u_123", "amount": 100}
        payload2 = {"amount": 100, "userId": "u_123"}
        hash1 = compute_request_hash(payload1)
        hash2 = compute_request_hash(payload2)
        assert hash1 == hash2

    def test_empty_payload(self):
        """Empty payload should hash consistently."""
        hash1 = compute_request_hash({})
        hash2 = compute_request_hash({})
        assert hash1 == hash2

    def test_semantic_enqueue_fields_affect_hash(self):
        """Changing enqueue semantics should change the hash even if payload matches."""
        payload = {"userId": "u_123", "amount": 100}
        hash1 = compute_request_hash(
            payload,
            queue_name="payments",
            job_type="charge",
            run_at=None,
            priority=0,
            max_attempts=3,
        )
        hash2 = compute_request_hash(
            payload,
            queue_name="payments",
            job_type="charge",
            run_at=None,
            priority=5,
            max_attempts=3,
        )
        assert hash1 != hash2

    def test_omitted_run_at_deduplicates_stable_requests(self):
        """Requests that omit runAt should hash the same across retries."""
        payload = {"userId": "u_123", "amount": 100}
        hash1 = compute_request_hash(
            payload,
            queue_name="payments",
            job_type="charge",
            run_at=None,
            priority=0,
            max_attempts=3,
        )
        hash2 = compute_request_hash(
            payload,
            queue_name="payments",
            job_type="charge",
            run_at=None,
            priority=0,
            max_attempts=3,
        )
        assert hash1 == hash2

    def test_nested_payload(self):
        """Nested structures should hash consistently."""
        payload = {
            "user": {"id": "u_123", "email": "user@example.com"},
            "metadata": {"source": "api"}
        }
        hash1 = compute_request_hash(payload)
        hash2 = compute_request_hash(payload)
        assert hash1 == hash2


class TestEnqueueJobRequest:
    """Test request schema validation."""

    def test_valid_minimal_request(self):
        """Minimal valid request should pass."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3
        }
        req = EnqueueJobRequest(**data)
        assert req.queue_name == "emails"
        assert req.job_type == "send_email"
        assert req.max_attempts == 3
        assert req.priority == 0  # default

    def test_valid_full_request(self):
        """Full request with all fields should pass."""
        now = datetime.now(timezone.utc)
        data = {
            "queueName": "payments",
            "jobType": "charge_card",
            "payload": {"cardId": "card_123", "amount": 1000},
            "runAt": now,
            "priority": 10,
            "maxAttempts": 5,
            "idempotencyKey": "charge-order-456"
        }
        req = EnqueueJobRequest(**data)
        assert req.queue_name == "payments"
        assert req.idempotency_key == "charge-order-456"
        assert req.priority == 10

    def test_missing_required_field_fails(self):
        """Missing required fields should fail validation."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"}
            # missing maxAttempts
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "maxAttempts" in str(exc_info.value)

    def test_invalid_max_attempts_fails(self):
        """max_attempts < 1 should fail."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 0
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "greater than or equal to 1" in str(exc_info.value)

    def test_empty_queue_name_fails(self):
        """Empty queue_name should fail."""
        data = {
            "queueName": "",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "queueName" in str(exc_info.value)

    def test_invalid_job_type_fails(self):
        """job_type with unsafe characters should fail."""
        data = {
            "queueName": "emails",
            "jobType": "send email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3,
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "jobType" in str(exc_info.value)

    def test_long_idempotency_key_fails(self):
        """idempotency_key > 255 chars should fail."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3,
            "idempotencyKey": "x" * 256
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "idempotencyKey" in str(exc_info.value)

    def test_invalid_idempotency_key_fails(self):
        """idempotency_key with unsafe characters should fail."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3,
            "idempotencyKey": "bad key",
        }
        with pytest.raises(ValidationError) as exc_info:
            EnqueueJobRequest(**data)
        assert "idempotencyKey" in str(exc_info.value)

    def test_alias_camel_case_works(self):
        """Camel case aliases should work."""
        data = {
            "queueName": "emails",
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3,
            "idempotencyKey": "test-key"
        }
        req = EnqueueJobRequest(**data)
        assert req.idempotency_key == "test-key"


class TestWorkerClaimRequest:
    """Test worker claim schema validation."""

    def test_valid_request_passes(self):
        data = {
            "workerId": "worker-email-1",
            "queueNames": ["emails", "webhooks"],
            "limit": 2,
        }
        req = WorkerClaimRequest(**data)
        assert req.worker_id == "worker-email-1"
        assert req.queue_names == ["emails", "webhooks"]

    def test_empty_queue_names_fail(self):
        data = {
            "workerId": "worker-email-1",
            "queueNames": [],
        }
        with pytest.raises(ValidationError) as exc_info:
            WorkerClaimRequest(**data)
        assert "queueNames" in str(exc_info.value)

    def test_duplicate_queue_names_fail(self):
        data = {
            "workerId": "worker-email-1",
            "queueNames": ["emails", "emails"],
        }
        with pytest.raises(ValidationError) as exc_info:
            WorkerClaimRequest(**data)
        assert "duplicates" in str(exc_info.value)

    def test_invalid_worker_id_fails(self):
        data = {
            "workerId": "worker id",
            "queueNames": ["emails"],
        }
        with pytest.raises(ValidationError) as exc_info:
            WorkerClaimRequest(**data)
        assert "workerId" in str(exc_info.value)


class TestEnqueueJobResponse:
    """Test response schema serialization."""

    def test_valid_response(self):
        """Valid response should serialize."""
        now = datetime.now(timezone.utc)
        data = {
            "jobId": "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3",
            "status": "AVAILABLE",
            "runAt": now,
            "deduplicated": False
        }
        resp = EnqueueJobResponse(**data)
        assert resp.job_id == "8c1f4c24-6a39-4c91-91f1-f8b04b6369e3"
        assert resp.status == "AVAILABLE"
        assert resp.deduplicated is False

    def test_response_serializes_to_json(self):
        """Response should serialize to JSON with correct aliases."""
        now = datetime.now(timezone.utc)
        resp = EnqueueJobResponse(
            job_id="test-id",
            status="PENDING",
            run_at=now,
            deduplicated=True
        )
        json_data = resp.model_dump(by_alias=True)
        assert "jobId" in json_data
        assert "runAt" in json_data
        assert json_data["deduplicated"] is True
