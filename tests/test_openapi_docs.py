"""Regression tests for generated OpenAPI/Swagger documentation."""

from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_openapi_schema_documents_main_api_surface():
    response = client.get("/openapi.json")
    assert response.status_code == 200

    schema = response.json()

    tag_names = {tag["name"] for tag in schema["tags"]}
    assert {
        "Health",
        "Producer API",
        "Worker API",
        "Admin API",
        "Observability",
    }.issubset(tag_names)

    assert "/metrics" not in schema["paths"]
    assert "/api/jobs" in schema["paths"]
    assert "/api/worker/claim" in schema["paths"]
    assert "/api/dlq/jobs/{job_id}/requeue" in schema["paths"]


def test_openapi_schema_includes_useful_examples_and_errors():
    schema = client.get("/openapi.json").json()

    enqueue_schema = schema["components"]["schemas"]["EnqueueJobRequest"]
    assert enqueue_schema["example"]["queueName"] == "emails"
    assert enqueue_schema["example"]["idempotencyKey"] == "welcome-user-123"

    claim_schema = schema["components"]["schemas"]["WorkerClaimRequest"]
    assert claim_schema["example"]["workerId"] == "worker-email-1"
    assert claim_schema["example"]["queueNames"] == ["emails", "webhooks"]

    list_schema = schema["components"]["schemas"]["ListJobsResponse"]
    assert list_schema["properties"]["jobs"]["items"]["$ref"].endswith("/JobSummary")

    requeue_operation = schema["paths"]["/api/dlq/jobs/{job_id}/requeue"]["post"]
    assert requeue_operation["summary"] == "Requeue a dead-lettered job"
    assert {"400", "404", "409"}.issubset(requeue_operation["responses"])
