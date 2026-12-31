from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_sample_incident(service_name: str = "sim-order-service") -> str:
    resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Test Recovery Verification",
            "service_name": service_name,
            "severity": "high",
            "description": "Verifying service health recovery after remediation",
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def _create_incident_with_plan(service_name: str = "sim-order-service") -> tuple[str, str]:
    incident_id = _create_sample_incident(service_name)
    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201, plan_resp.text
    return incident_id, plan_resp.json()["id"]


def test_verify_allowlist_blocks_non_simulation_service():
    incident_id = _create_sample_incident("devops-agent-postgres")
    resp = client.post(f"/api/v1/incidents/{incident_id}/verify")
    assert resp.status_code == 403
    assert "not allowlisted" in resp.json()["detail"].lower()


def test_verify_requires_remediation_plan():
    incident_id = _create_sample_incident("sim-order-service")
    resp = client.post(f"/api/v1/incidents/{incident_id}/verify")
    assert resp.status_code == 409
    assert "remediation plan" in resp.json()["detail"].lower()


def test_verify_healthy_service_succeeds_and_persists():
    incident_id, plan_id = _create_incident_with_plan("sim-order-service")
    fake_resp = httpx.Response(
        200,
        json={"status": "ok", "service": "sim-order-service", "state": "healthy"},
    )
    with patch("app.services.verification.httpx.get", return_value=fake_resp) as mock_get:
        resp = client.post(f"/api/v1/incidents/{incident_id}/verify")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert mock_get.call_count == 1
    assert body["healthy"] is True
    assert body["remediation_plan_id"] == plan_id
    assert body["attempts_used"] == 1
    assert body["http_code"] == 200
    assert body["resolved_at"] is not None

    records_resp = client.get(f"/api/v1/incidents/{incident_id}/verifications")
    assert records_resp.status_code == 200
    records = records_resp.json()
    assert len(records) == 1
    assert records[0]["tool_name"] == "verify_service_health"
    assert records[0]["remediation_plan_id"] == plan_id
    assert records[0]["status"] == "succeeded"


def test_verify_retries_and_stops_when_unhealthy():
    incident_id, _ = _create_incident_with_plan("sim-auth-service")
    fake_resp = httpx.Response(
        503,
        json={"status": "unhealthy", "state": "db_timeout"},
    )
    with patch("app.services.verification.httpx.get", return_value=fake_resp) as mock_get:
        resp = client.post(
            f"/api/v1/incidents/{incident_id}/verify",
            json={"max_attempts": 3, "retry_delay_seconds": 0.0},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert mock_get.call_count == 3
    assert body["healthy"] is False
    assert body["attempts_used"] == 3
    assert body["error_message"] is not None

    records_resp = client.get(f"/api/v1/incidents/{incident_id}/verifications")
    assert records_resp.status_code == 200
    assert records_resp.json()[0]["status"] == "failed"


def test_verify_recovers_on_second_attempt():
    incident_id, _ = _create_incident_with_plan("sim-order-service")
    responses = [
        httpx.Response(503, json={"status": "unhealthy", "state": "starting"}),
        httpx.Response(200, json={"status": "healthy", "state": "healthy"}),
    ]
    with patch("app.services.verification.httpx.get", side_effect=responses) as mock_get:
        resp = client.post(
            f"/api/v1/incidents/{incident_id}/verify",
            json={"max_attempts": 3, "retry_delay_seconds": 0.0},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert mock_get.call_count == 2
    assert body["healthy"] is True
    assert body["attempts_used"] == 2
