from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_incident_crud_lifecycle(client: TestClient):
    payload = {
        "title": "Payment API high latency",
        "description": "Response time crossed 5s threshold",
        "service_name": "payment-service",
        "environment": "local-docker",
        "severity": "high",
        "source": "alert",
        "alert_payload": {"p95_ms": 5400},
    }

    create_resp = client.post("/api/v1/incidents", json=payload)
    assert create_resp.status_code == 201
    created = create_resp.json()
    incident_id = created["id"]
    assert created["title"] == payload["title"]
    assert created["severity"] == "high"
    assert created["status"] == "open"
    assert created["resolved_at"] is None

    try:
        get_resp = client.get(f"/api/v1/incidents/{incident_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["id"] == incident_id

        list_resp = client.get(
            "/api/v1/incidents",
            params={"status": "open", "service_name": "payment-service"},
        )
        assert list_resp.status_code == 200
        ids = [item["id"] for item in list_resp.json()]
        assert incident_id in ids

        patch_resp = client.patch(
            f"/api/v1/incidents/{incident_id}",
            json={"status": "resolved", "severity": "critical"},
        )
        assert patch_resp.status_code == 200
        updated = patch_resp.json()
        assert updated["status"] == "resolved"
        assert updated["severity"] == "critical"
        assert updated["resolved_at"] is not None
    finally:
        delete_resp = client.delete(f"/api/v1/incidents/{incident_id}")
        assert delete_resp.status_code == 204

    missing_resp = client.get(f"/api/v1/incidents/{incident_id}")
    assert missing_resp.status_code == 404


def test_get_missing_incident_returns_404(client: TestClient):
    random_id = str(uuid4())
    response = client.get(f"/api/v1/incidents/{random_id}")
    assert response.status_code == 404
    assert response.json()["detail"] == "Incident not found"


def test_create_incident_validation_error(client: TestClient):
    response = client.post(
        "/api/v1/incidents",
        json={"title": "ab", "service_name": "auth-service", "severity": "urgent"},
    )
    assert response.status_code == 422
