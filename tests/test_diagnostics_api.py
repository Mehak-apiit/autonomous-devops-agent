from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app

ORDER_URL = "http://127.0.0.1:8101"


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_diagnose_incident_persists_mcp_evidence(client: TestClient):
    create_resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Order service DB timeout",
            "description": "Elevated 503 responses on readiness probe",
            "service_name": "sim-order-service",
            "severity": "critical",
            "source": "alert",
        },
    )
    assert create_resp.status_code == 201
    incident_id = create_resp.json()["id"]

    try:
        fault_resp = httpx.post(
            f"{ORDER_URL}/simulate/fault",
            json={"mode": "db_timeout", "reason": "day6 diagnostic api test"},
            timeout=5.0,
        )
        assert fault_resp.status_code == 200

        diag_resp = client.post(
            f"/api/v1/incidents/{incident_id}/diagnose",
            json={"tail_lines": 30},
        )
        assert diag_resp.status_code == 200
        body = diag_resp.json()
        assert body["incident_id"] == incident_id
        assert body["service_name"] == "sim-order-service"
        assert body["incident_status"] == "investigating"
        assert body["total_tools"] == 4
        assert body["succeeded_tools"] == 4
        assert body["failed_tools"] == 0

        by_tool = {item["tool_name"]: item for item in body["diagnostics"]}
        assert set(by_tool.keys()) == {
            "get_container_status",
            "check_service_health",
            "get_service_metrics",
            "get_service_logs",
        }
        assert by_tool["check_service_health"]["raw_output"]["http_status"] == 503
        assert by_tool["check_service_health"]["raw_output"]["mode"] == "db_timeout"
        assert by_tool["get_service_metrics"]["raw_output"]["metrics"]["db_pool_active"] == 100
        log_events = [
            entry.get("event")
            for entry in by_tool["get_service_logs"]["raw_output"]["logs"]
        ]
        assert "db_query_timeout" in log_events

        list_resp = client.get(f"/api/v1/incidents/{incident_id}/diagnostics")
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 4

        inc_resp = client.get(f"/api/v1/incidents/{incident_id}")
        assert inc_resp.status_code == 200
        assert inc_resp.json()["status"] == "investigating"
    finally:
        httpx.post(f"{ORDER_URL}/simulate/recover", timeout=5.0)
        del_resp = client.delete(f"/api/v1/incidents/{incident_id}")
        assert del_resp.status_code == 204


def test_diagnose_non_allowlisted_service_marks_failed(client: TestClient):
    create_resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Blocked container test",
            "service_name": "devops-agent-postgres",
            "severity": "medium",
            "source": "manual",
        },
    )
    assert create_resp.status_code == 201
    incident_id = create_resp.json()["id"]

    try:
        diag_resp = client.post(f"/api/v1/incidents/{incident_id}/diagnose")
        assert diag_resp.status_code == 200
        body = diag_resp.json()
        assert body["incident_status"] == "failed"
        assert body["total_tools"] == 4
        assert body["succeeded_tools"] == 0
        assert body["failed_tools"] == 4
        for item in body["diagnostics"]:
            assert item["success"] is False
            assert "allowlisted" in (item["error_message"] or "").lower()
    finally:
        del_resp = client.delete(f"/api/v1/incidents/{incident_id}")
        assert del_resp.status_code == 204


def test_diagnose_missing_incident_returns_404(client: TestClient):
    random_id = str(uuid4())
    assert client.post(f"/api/v1/incidents/{random_id}/diagnose").status_code == 404
    assert client.get(f"/api/v1/incidents/{random_id}/diagnostics").status_code == 404


def test_diagnose_invalid_log_level_returns_422(client: TestClient):
    random_id = str(uuid4())
    resp = client.post(
        f"/api/v1/incidents/{random_id}/diagnose",
        json={"log_level": "VERBOSE"},
    )
    assert resp.status_code == 422
