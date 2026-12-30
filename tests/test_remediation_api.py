from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_sample_incident(service_name: str = "sim-order-service") -> str:
    resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Test DB Timeout",
            "service_name": service_name,
            "severity": "high",
            "description": "Order service experiencing simulated db_timeout",
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


def test_execute_blocked_without_approval():
    incident_id = _create_sample_incident("sim-order-service")
    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201, plan_resp.text
    plan_id = plan_resp.json()["id"]

    exec_resp = client.post(f"/api/v1/remediation/plans/{plan_id}/execute")
    assert exec_resp.status_code == 403
    assert "not been approved" in exec_resp.json()["detail"].lower()


def test_allowlist_blocks_non_simulation_service():
    incident_id = _create_sample_incident("devops-agent-postgres")
    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201
    plan_id = plan_resp.json()["id"]

    # Approve first to verify defense-in-depth allowlist block
    approve_resp = client.post(
        f"/api/v1/remediation/plans/{plan_id}/approve",
        json={"decision": "approved", "reviewer": "mehak", "comment": "Testing allowlist"},
    )
    assert approve_resp.status_code == 201

    exec_resp = client.post(f"/api/v1/remediation/plans/{plan_id}/execute")
    assert exec_resp.status_code == 403
    assert "not allowlisted" in exec_resp.json()["detail"].lower()


def test_approve_and_execute_mocked_docker_restart():
    incident_id = _create_sample_incident("sim-auth-service")
    plan_resp = client.post(f"/api/v1/incidents/{incident_id}/plan")
    assert plan_resp.status_code == 201
    plan_id = plan_resp.json()["id"]

    approve_resp = client.post(
        f"/api/v1/remediation/plans/{plan_id}/approve",
        json={"decision": "approved", "reviewer": "mehak", "comment": "Approved for restart"},
    )
    assert approve_resp.status_code == 201

    fake_proc = SimpleNamespace(returncode=0, stdout="sim-auth-service\n", stderr="")
    with patch("app.services.remediation.subprocess.run", return_value=fake_proc):
        exec_resp = client.post(f"/api/v1/remediation/plans/{plan_id}/execute")

    assert exec_resp.status_code == 200, exec_resp.text
    body = exec_resp.json()
    assert body["status"] == "succeeded"
    assert body["parameters"]["target_service"] == "sim-auth-service"

    actions_resp = client.get(f"/api/v1/remediation/plans/{plan_id}/actions")
    assert actions_resp.status_code == 200
    assert len(actions_resp.json()) >= 1
