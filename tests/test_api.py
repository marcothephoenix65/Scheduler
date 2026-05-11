"""Tests for FastAPI app endpoints."""

from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_health_endpoint():
    """Health endpoint should return ok status."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_endpoint():
    """Readiness endpoint should return ok status when the database is reachable."""
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
