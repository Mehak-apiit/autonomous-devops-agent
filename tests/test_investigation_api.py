from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent.analysis import heuristic_root_cause_analysis, parse_llm_json
from app.main import app

ORDER_URL =ORDER_URL = "http://127.0.0.1:8101"



@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_parse_llm_json_and_heuristic_edge_cases():
    fenced = """```json
    {
      "summary": "DB connection pool reached 100/100 causing 503 readiness failures.",
      "category": "Database Timeout",
      "confidence": 0.91,
      "evidence": ["db_pool_active=100", "HTTP 503"]
    }
    ```"""
    draft = parse_llm_json(fenced)
    assert draft.category == "database_timeout"
    assert draft.confidence == 0.91
    assert len(draft.evidence) == 2

    with pytest.raises(ValueError):
        parse_llm_json("No JSON here at all")

    # Healthy live state should NOT be misclassified by stale historical error logs
    stale_log_diagnostics = [
        {
            "tool_name": "get_container_status",
            "success": True,
            "raw_output": {"status": "running", "running": True, "exit_code": 0, "oom_killed": False},
        },
        {
            "tool_name": "check_service_health",
            "success": True,
            "raw_output": {"reachable": True, "http_status": 200, "status": "healthy", "mode": "healthy"},
        },
        {
            "tool_name": "get_service_metrics",
            "success": True,
            "raw_output": {"metrics": {"mode": "healthy", "memory_percent": 35.0, "error_rate_percent": 0.0, "db_pool_active": 10}},
        },
        {
            "tool_name": "get_service_logs",
            "success": True,
            "raw_output": {"logs": [{"level": "ERROR", "event": "db_query_timeout"}]},
        },
    ]
    healthy_result = heuristic_root_cause_analysis("sim-order-service", stale_log_diagnostics)
    assert healthy_result.category == "healthy_no_fault"


def test_investigate_db_timeout_persists_root_cause_and_execution(client: TestClient):
    create_resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Order service DB pool exhausted",
            "description": "Readiness probe returning 503 during load",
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
            json={"mode": "db_timeout", "reason": "day7 investigation graph test"},
            timeout=5.0,
        )
        assert fault_resp.status_code == 200

        inv_resp = client.post(
            f"/api/v1/incidents/{incident_id}/investigate",
            json={"tail_lines": 30, "use_llm": False},
        )
        assert inv_resp.status_code == 200
        body = inv_resp.json()
        assert body["incident_id"] == incident_id
        assert body["incident_status"] == "investigating"
        assert body["analysis_source"] == "heuristic"
        assert body["total_tools"] == 4
        assert body["succeeded_tools"] == 4
        assert body["failed_tools"] == 0

        execution = body["execution"]
        assert execution["status"] == "completed"
        assert execution["attempt_count"] == 1
        assert execution["current_node"] == "finalize_investigation"
        assert execution["state_snapshot"]["node_history"] == [
            "collect_diagnostics",
            "analyze_root_cause",
            "finalize_investigation",
        ]

        root_cause = body["root_cause"]
        assert root_cause is not None
        assert root_cause["category"] == "database_timeout"
        assert root_cause["confidence"] >= 0.8
        assert len(root_cause["evidence"]) >= 1

        rc_list = client.get(f"/api/v1/incidents/{incident_id}/root-causes")
        assert rc_list.status_code == 200
        assert len(rc_list.json()) == 1

        exec_list = client.get(f"/api/v1/incidents/{incident_id}/executions")
        assert exec_list.status_code == 200
        assert len(exec_list.json()) == 1
    finally:
        httpx.post(f"{ORDER_URL}/simulate/recover", timeout=5.0)
        del_resp = client.delete(f"/api/v1/incidents/{incident_id}")
        assert del_resp.status_code == 204


def test_investigate_blocked_service_routes_to_failure_node(client: TestClient):
    create_resp = client.post(
        "/api/v1/incidents",
        json={
            "title": "Blocked container investigation test",
            "service_name": "devops-agent-postgres",
            "severity": "medium",
            "source": "manual",
        },
    )
    assert create_resp.status_code == 201
    incident_id = create_resp.json()["id"]

    try:
        inv_resp = client.post(
            f"/api/v1/incidents/{incident_id}/investigate",
            json={"use_llm": False},
        )
        assert inv_resp.status_code == 200
        body = inv_resp.json()
        assert body["incident_status"] == "failed"
        assert body["total_tools"] == 4
        assert body["succeeded_tools"] == 0
        assert body["failed_tools"] == 4
        assert body["root_cause"] is None
        assert body["execution"]["status"] == "failed"
        assert body["execution"]["current_node"] == "record_failure"
        assert body["execution"]["state_snapshot"]["node_history"] == [
            "collect_diagnostics",
            "record_failure",
        ]

        assert client.get(f"/api/v1/incidents/{incident_id}/root-causes").json() == []
        assert len(client.get(f"/api/v1/incidents/{incident_id}/executions").json()) == 1
    finally:
        del_resp = client.delete(f"/api/v1/incidents/{incident_id}")
        assert del_resp.status_code == 204


def test_investigate_missing_incident_and_invalid_log_level(client: TestClient):
    random_id = str(uuid4())
    assert client.post(f"/api/v1/incidents/{random_id}/investigate").status_code == 404
    assert client.get(f"/api/v1/incidents/{random_id}/root-causes").status_code == 404
    assert client.get(f"/api/v1/incidents/{random_id}/executions").status_code == 404

    resp = client.post(
        f"/api/v1/incidents/{random_id}/investigate",
        json={"log_level": "VERBOSE"},
    )
    assert resp.status_code == 422
