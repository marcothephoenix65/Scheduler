"""Tests for API key and admin key protections on /api endpoints."""

from datetime import datetime, timedelta, timezone

import uuid
from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.core.config import settings
from app.models import Job, JobStatus
from app.db import SessionLocal

client = TestClient(app)


def make_job(db_session, **kwargs):
    defaults = {
        "queue_name": "test_queue",
        "job_type": "test_job",
        "payload_json": {"task": "test"},
        "status": JobStatus.AVAILABLE,
        "max_attempts": 3,
        "priority": 0,
    }
    defaults.update(kwargs)
    job = Job(**defaults)
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    return job


@pytest.fixture()
def db_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def test_api_routes_require_api_key_when_configured(db_session, monkeypatch):
    # Configure an API key
    monkeypatch.setattr(settings, "api_key", "user-secret")

    # Create a job so GET /api/jobs returns something
    job = make_job(db_session, queue_name="emails")

    # No header -> 401
    resp = client.get("/api/jobs")
    assert resp.status_code == 401

    # With correct X-API-Key -> allowed
    resp = client.get("/api/jobs", headers={"X-API-Key": "user-secret"})
    assert resp.status_code == 200


def test_admin_requeue_requires_admin_key_when_configured(db_session, monkeypatch):
    # Configure an admin key (separate from api_key)
    monkeypatch.setattr(settings, "admin_api_key", "admin-secret")

    # Create a dead-lettered job
    job = make_job(db_session, status=JobStatus.DEAD_LETTERED)

    # No header -> 401
    resp = client.post(f"/api/dlq/jobs/{job.job_id}/requeue")
    assert resp.status_code == 401

    # Wrong header -> 401
    resp = client.post(
        f"/api/dlq/jobs/{job.job_id}/requeue", headers={"X-Admin-Api-Key": "wrong"})
    assert resp.status_code == 401

    # Correct admin header -> 200 (or 201-like success)
    resp = client.post(
        f"/api/dlq/jobs/{job.job_id}/requeue", headers={"X-Admin-Api-Key": "admin-secret"}
    )
    assert resp.status_code == 200
