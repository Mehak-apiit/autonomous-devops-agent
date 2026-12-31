from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from app.core.database import get_session
from app.main import app
from app.models.incident import RootCause

client = TestClient(app)


def _create_sample_incident(service_name: str = "sim-order-service") -> str:
    resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Order Service DB Timeout",
            "service_name": service_name,
            "severity": "high",
            "description": "Simulated db_timeout affecting checkout requests",
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def _seed_root_cause(incident_id: str) -> None:
    gen = get_session()
    session = next(gen)
    try:
        rc = RootCause(
            incident_id=UUID(incident_id),
            summary="Database connection pool exhausted on sim-order-service",
            category="db_timeout",
            confidence=0.92,
            evidence=["HTTP 503 on /health", "db_pool_active=100"],
        )
        session.add(rc)
        session.commit()
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def test_get_report_returns_404_before_generation():
    incident_id = _create_sample_incident()
    resp = client.get(f"/api/v1/incidents/{incident_id}/report")
    assert resp.status_code == 404


def test_generate_report_full_lifecycle_deterministic():
    incident_id = _create_sample_incident("sim-order-service")
    _seed_root_cause(incident_id)

    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201, plan_resp.text
    plan_data = plan_resp.json()
    assert plan_data["action_type"] == "restart_container"
    plan_id = plan_data["id"]

    approve_resp = client.post(
        f"/api/v1/remediation/plans/{plan_id}/approve",
        json={"decision": "approved", "reviewer": "mehak", "comment": "Safe sandbox restart"},
    )
    assert approve_resp.status_code == 201

    fake_proc = SimpleNamespace(returncode=0, stdout="sim-order-service\n", stderr="")
    with patch("app.services.remediation.subprocess.run", return_value=fake_proc):
        exec_resp = client.post(f"/api/v1/remediation/plans/{plan_id}/execute")
    assert exec_resp.status_code == 200, exec_resp.text

    fake_health = httpx.Response(200, json={"status": "healthy", "state": "healthy"})
    with patch("app.services.verification.httpx.get", return_value=fake_health):
        verify_resp = client.post(f"/api/v1/incidents/{incident_id}/verify")
    assert verify_resp.status_code == 200, verify_resp.text

    report_resp = client.post(
        f"/api/v1/incidents/{incident_id}/report",
        json={"use_llm": False},
    )
    assert report_resp.status_code == 201, report_resp.text
    body = report_resp.json()

    assert body["incident_id"] == incident_id
    assert "db_timeout" in body["root_cause_summary"].lower()
    assert "recovered" in body["verification_result"].lower()
    assert len(body["recommendations"]) >= 1

    stages = {item["stage"] for item in body["timeline"]}
    assert "incident_detected" in stages
    assert "root_cause_analysis" in stages
    assert "remediation_plan" in stages
    assert "human_approval" in stages
    assert "remediation_action" in stages
    assert "verification" in stages
    assert "incident_resolved" in stages

    tools = {item["tool_name"] for item in body["actions_taken"]}
    assert "restart_container" in tools
    assert "verify_service_health" in tools

    get_resp = client.get(f"/api/v1/incidents/{incident_id}/report")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == body["id"]


def test_generate_report_handles_minimal_incident():
    incident_id = _create_sample_incident("sim-auth-service")
    resp = client.post(
        f"/api/v1/incidents/{incident_id}/report",
        json={"use_llm": False},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert "not yet verified" in body["verification_result"].lower()
    assert "no root cause" in body["root_cause_summary"].lower()
    assert len(body["executive_summary"]) > 0
    assert len(body["recommendations"]) >= 1


def test_regenerate_report_upserts_and_blocks_when_disabled():
    incident_id = _create_sample_incident("sim-order-service")

    first = client.post(
        f"/api/v1/incidents/{incident_id}/report",
        json={"use_llm": False},
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]

    blocked = client.post(
        f"/api/v1/incidents/{incident_id}/report",
        json={"use_llm": False, "regenerate": False},
    )
    assert blocked.status_code == 409

    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201

    fake_health = httpx.Response(200, json={"status": "healthy", "state": "healthy"})
    with patch("app.services.verification.httpx.get", return_value=fake_health):
        verify_resp = client.post(f"/api/v1/incidents/{incident_id}/verify")
    assert verify_resp.status_code == 200

    updated = client.post(
        f"/api/v1/incidents/{incident_id}/report",
        json={"use_llm": False, "regenerate": True},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["id"] == first_id
    assert "recovered" in body["verification_result"].lower()


def test_generate_report_falls_back_when_llm_unavailable():
    incident_id = _create_sample_incident("sim-auth-service")
    with patch("app.services.reporting._try_llm_summary", return_value=None):
        resp = client.post(
            f"/api/v1/incidents/{incident_id}/report",
            json={"use_llm": True},
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert "sim-auth-service" in body["executive_summary"]
    assert len(body["recommendations"]) >= 1
