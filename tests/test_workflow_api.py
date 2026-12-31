from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agent.workflow_graph import WorkflowDependencies, WorkflowState
from app.main import app
from app.services import workflow as workflow_service

client = TestClient(app)


def _create_test_incident(service_name: str = "sim-order-service") -> str:
    response = client.post(
        "/api/v1/incidents",
        json={
            "title": "Day 10 E2E Workflow Test Incident",
            "description": "Simulated high latency for unified LangGraph workflow test.",
            "severity": "high",
            "service_name": service_name,
        },
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


def _make_fake_deps(plan_id: str, calls: list[str]) -> WorkflowDependencies:
    async def diagnose(state: WorkflowState) -> dict:
        calls.append("diagnose")
        return {"ok": True, "service": state.get("target_service")}

    async def rca(state: WorkflowState) -> dict:
        calls.append("rca")
        return {"category": "high_latency", "confidence": 0.9}

    async def plan(state: WorkflowState) -> dict:
        calls.append("plan")
        return {
            "id": plan_id,
            "action_type": "restart_service",
            "target_service": state.get("target_service") or "sim-order-service",
            "risk_level": "medium",
            "rationale": "Latency spike detected",
            "expected_outcome": "Service recovers to healthy state",
        }

    async def apply_approval(state: WorkflowState) -> dict:
        calls.append(f"approve:{state.get('approval_decision')}")
        return {"decision": state.get("approval_decision")}

    async def execute(state: WorkflowState) -> dict:
        calls.append("execute")
        return {"status": "succeeded", "succeeded": True}

    async def verify(state: WorkflowState) -> dict:
        calls.append("verify")
        return {"status": "resolved", "passed": True}

    async def report(state: WorkflowState) -> dict:
        calls.append("report")
        return {"summary": "Report generated"}

    return WorkflowDependencies(
        diagnose=diagnose,
        rca=rca,
        plan=plan,
        apply_approval=apply_approval,
        execute=execute,
        verify=verify,
        report=report,
    )


def test_workflow_happy_path_approve_and_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    incident_id = _create_test_incident()
    plan_id = str(uuid4())
    calls: list[str] = []
    fake_deps = _make_fake_deps(plan_id=plan_id, calls=calls)

    monkeypatch.setattr(workflow_service, "_build_deps", lambda **_: fake_deps)

    # 1. Start workflow -> human_approval par pause hona chahiye
    start_resp = client.post(
        f"/api/v1/workflows/incidents/{incident_id}/start",
        json={"target_service": "sim-order-service", "regenerate_report": True},
    )
    assert start_resp.status_code == 200, start_resp.text
    start_data = start_resp.json()
    assert start_data["status"] == "paused"
    assert start_data["paused_for_approval"] is True
    assert start_data["current_node"] == "human_approval"
    assert start_data["incident_status"] == "awaiting_approval"
    assert start_data["plan_id"] == plan_id
    assert calls == ["diagnose", "rca", "plan"]

    thread_id = start_data["thread_id"]

    # 2. Resume with approval -> execute -> verify -> report -> completed
    resume_resp = client.post(
        f"/api/v1/workflows/incidents/{incident_id}/resume?thread_id={thread_id}",
        json={"decision": "approved", "decided_by": "mehak", "comment": "Safe to restart"},
    )
    assert resume_resp.status_code == 200, resume_resp.text
    resume_data = resume_resp.json()
    assert resume_data["status"] == "completed"
    assert resume_data["paused_for_approval"] is False
    assert resume_data["approval_decision"] == "approved"
    assert resume_data["execution_succeeded"] is True
    assert resume_data["verification_passed"] is True
    assert resume_data["report_generated"] is True
    assert resume_data["incident_status"] == "resolved"
    # Verify resume par plan dubara run nahi hua!
    assert calls == ["diagnose", "rca", "plan", "approve:approved", "execute", "verify", "report"]

    # 3. Completed workflow ko dobara resume karne par 409
    second_resume = client.post(
        f"/api/v1/workflows/incidents/{incident_id}/resume?thread_id={thread_id}",
        json={"decision": "approved", "decided_by": "mehak"},
    )
    assert second_resume.status_code == 409

    # 4. Execution history endpoints
    list_resp = client.get(f"/api/v1/workflows/incidents/{incident_id}/executions")
    assert list_resp.status_code == 200
    assert any(item["thread_id"] == thread_id for item in list_resp.json())

    get_resp = client.get(f"/api/v1/workflows/executions/{thread_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "completed"


def test_workflow_rejection_skips_execute_and_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    incident_id = _create_test_incident()
    plan_id = str(uuid4())
    calls: list[str] = []
    fake_deps = _make_fake_deps(plan_id=plan_id, calls=calls)

    monkeypatch.setattr(workflow_service, "_build_deps", lambda **_: fake_deps)

    start_resp = client.post(
        f"/api/v1/workflows/incidents/{incident_id}/start",
        json={},
    )
    assert start_resp.status_code == 200, start_resp.text
    thread_id = start_resp.json()["thread_id"]

    resume_resp = client.post(
        f"/api/v1/workflows/incidents/{incident_id}/resume?thread_id={thread_id}",
        json={"decision": "rejected", "decided_by": "mehak", "comment": "Investigate more first"},
    )
    assert resume_resp.status_code == 200, resume_resp.text
    resume_data = resume_resp.json()
    assert resume_data["status"] == "completed"
    assert resume_data["incident_status"] == "rejected"
    assert resume_data["report_generated"] is True
    assert calls == ["diagnose", "rca", "plan", "approve:rejected", "report"]


def test_workflow_not_found_guards() -> None:
    fake_incident_id = str(uuid4())
    resp = client.post(f"/api/v1/workflows/incidents/{fake_incident_id}/start", json={})
    assert resp.status_code == 404

    missing_thread = client.get(f"/api/v1/workflows/executions/missing-{uuid4().hex[:6]}")
    assert missing_thread.status_code == 404
