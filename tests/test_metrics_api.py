from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from app.main import app


client = TestClient(app)


def get_metric_sample(metrics_text: str, sample_name: str, labels: dict[str, str]) -> float | None:
    for family in text_string_to_metric_families(metrics_text):
        for sample in family.samples:
            if sample.name != sample_name:
                continue
            if all(sample.labels.get(key) == value for key, value in labels.items()):
                return sample.value
    return None


def test_metrics_endpoint_exposes_custom_metrics():
    response = client.get("/metrics")

    assert response.status_code == 200
    body = response.text
    assert "scheduler_jobs_enqueued_total" in body
    assert "scheduler_queue_job_depth" in body
    assert "scheduler_enqueue_latency_seconds_bucket" in body


def test_enqueue_updates_prometheus_metrics_and_queue_depth(db_session):
    queue_name = "metrics_queue"

    before = client.get("/metrics").text
    before_total = get_metric_sample(
        before,
        "scheduler_jobs_enqueued_total",
        {"queue_name": queue_name, "status": "AVAILABLE"},
    ) or 0.0

    response = client.post(
        "/api/jobs",
        json={
            "queueName": queue_name,
            "jobType": "send_email",
            "payload": {"to": "user@example.com"},
            "maxAttempts": 3,
        },
    )

    assert response.status_code == 200

    metrics_text = client.get("/metrics").text
    after_total = get_metric_sample(
        metrics_text,
        "scheduler_jobs_enqueued_total",
        {"queue_name": queue_name, "status": "AVAILABLE"},
    ) or 0.0
    available_depth = get_metric_sample(
        metrics_text,
        "scheduler_queue_job_depth",
        {"queue_name": queue_name, "status": "AVAILABLE"},
    )
    oldest_age = get_metric_sample(
        metrics_text,
        "scheduler_queue_oldest_available_job_age_seconds",
        {"queue_name": queue_name},
    )

    assert after_total == before_total + 1
    assert available_depth == 1
    assert oldest_age is not None
    assert oldest_age >= 0
