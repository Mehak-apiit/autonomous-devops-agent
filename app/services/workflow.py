from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, status
from langgraph.types import Command
from sqlmodel import Session, desc, select

from app.agent.workflow_graph import (
    WorkflowDependencies,
    WorkflowState,
    compile_incident_workflow,
)
from app.models.incident import (
    AgentExecution,
    AgentExecutionStatus,
    Incident,
    IncidentStatus,
)
from app.schemas.workflow import WorkflowResponse, WorkflowResumeRequest, WorkflowStartRequest

# Apne repo ke exact endpoint paths (Day 6/7 agar alag ho to sirf yahi dict edit karein)
WORKFLOW_API_PATHS = {
    "diagnose": "/api/v1/incidents/{incident_id}/diagnose",
    "rca": "/api/v1/incidents/{incident_id}/investigate",
    "plan": "/api/v1/incidents/{incident_id}/plan",
    "approve": "/api/v1/remediation/plans/{plan_id}/approve",
    "execute": "/api/v1/remediation/plans/{plan_id}/execute",
    "verify": "/api/v1/incidents/{incident_id}/verify",
    "report": "/api/v1/incidents/{incident_id}/report",
}



def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_snapshot(state: WorkflowState) -> dict[str, Any]:
    """DB JSON column ke liye compact, serializable snapshot."""
    return {
        "incident_id": state.get("incident_id"),
        "thread_id": state.get("thread_id"),
        "current_node": state.get("current_node"),
        "plan_id": state.get("plan_id"),
        "approval_decision": state.get("approval_decision"),
        "decided_by": state.get("decided_by"),
        "execution_succeeded": state.get("execution_succeeded"),
        "verification_passed": state.get("verification_passed"),
        "report_generated": state.get("report_generated", False),
        "error_message": state.get("error_message"),
    }


def _extract_interrupt_payload(graph_result: dict[str, Any]) -> dict[str, Any] | None:
    interrupts = graph_result.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0]
    value = getattr(first, "value", first)
    if isinstance(value, dict):
        return value
    return {"message": str(value)}


async def _post_internal(
    app: FastAPI,
    path: str,
    payload: dict[str, Any] | None = None,
    allowed_statuses: tuple[int, ...] = (200, 201),
) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://internal-workflow",
        timeout=120.0,
    ) as client:
        response = await client.post(path, json=payload or {})
    if response.status_code not in allowed_statuses:
        raise RuntimeError(
            f"Workflow step failed ({response.status_code}) on {path}: {response.text}"
        )
    if not response.content:
        return {}
    data = response.json()
    return data if isinstance(data, dict) else {"items": data}


def _build_deps(
    app: FastAPI,
    session: Session,
    execution_id: UUID,
) -> WorkflowDependencies:
    async def on_node_transition(node_name: str, state: WorkflowState) -> None:
        execution = session.get(AgentExecution, execution_id)
        if execution is None:
            return
        execution.current_node = node_name
        execution.state_snapshot = _safe_snapshot(state)
        session.add(execution)
        session.commit()

    async def diagnose(state: WorkflowState) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if state.get("target_service"):
            payload["service_name"] = state["target_service"]
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["diagnose"].format(incident_id=state["incident_id"]),
            payload=payload,
        )

    async def rca(state: WorkflowState) -> dict[str, Any]:
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["rca"].format(incident_id=state["incident_id"]),
        )

    async def plan(state: WorkflowState) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if state.get("target_service"):
            payload["target_service"] = state["target_service"]
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["plan"].format(incident_id=state["incident_id"]),
            payload=payload,
        )

    async def apply_approval(state: WorkflowState) -> dict[str, Any]:
        plan_id = state.get("plan_id")
        if not plan_id:
            raise RuntimeError("Missing plan_id before approval step.")
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["approve"].format(plan_id=plan_id),
            payload={
                "decision": state.get("approval_decision", "rejected"),
                "decided_by": state.get("decided_by", "unknown"),
                "comment": state.get("approval_comment"),
            },
        )

    async def execute(state: WorkflowState) -> dict[str, Any]:
        plan_id = state.get("plan_id")
        if not plan_id:
            raise RuntimeError("Missing plan_id before execute step.")
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["execute"].format(plan_id=plan_id),
        )

    async def verify(state: WorkflowState) -> dict[str, Any]:
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["verify"].format(incident_id=state["incident_id"]),
        )

    async def report(state: WorkflowState) -> dict[str, Any]:
        return await _post_internal(
            app,
            WORKFLOW_API_PATHS["report"].format(incident_id=state["incident_id"]),
            payload={"regenerate": bool(state.get("regenerate_report", True))},
        )

    return WorkflowDependencies(
        diagnose=diagnose,
        rca=rca,
        plan=plan,
        apply_approval=apply_approval,
        execute=execute,
        verify=verify,
        report=report,
        on_node_transition=on_node_transition,
    )


def _to_workflow_response(
    execution: AgentExecution,
    incident: Incident | None,
    state: dict[str, Any],
    interrupt_payload: dict[str, Any] | None,
) -> WorkflowResponse:
    raw_plan_id = state.get("plan_id")
    parsed_plan_id = UUID(str(raw_plan_id)) if raw_plan_id else None
    return WorkflowResponse(
        execution_id=execution.id,
        incident_id=execution.incident_id,
        thread_id=execution.thread_id,
        status=execution.status,
        incident_status=incident.status if incident else None,
        current_node=execution.current_node,
        paused_for_approval=interrupt_payload is not None,
        interrupt_payload=interrupt_payload,
        plan_id=parsed_plan_id,
        approval_decision=state.get("approval_decision"),
        execution_succeeded=state.get("execution_succeeded"),
        verification_passed=state.get("verification_passed"),
        report_generated=bool(state.get("report_generated", False)),
        attempt_count=execution.attempt_count,
        error_message=execution.error_message,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
    )


def _update_incident_status(
    session: Session,
    incident_id: UUID,
    new_status: IncidentStatus,
) -> Incident | None:
    incident = session.get(Incident, incident_id)
    if incident is None:
        return None
    incident.status = new_status
    if new_status == IncidentStatus.RESOLVED and incident.resolved_at is None:
        incident.resolved_at = _utc_now()
    session.add(incident)
    session.commit()
    session.refresh(incident)
    return incident


async def start_incident_workflow(
    app: FastAPI,
    session: Session,
    incident_id: UUID,
    request: WorkflowStartRequest,
    custom_deps: WorkflowDependencies | None = None,
) -> WorkflowResponse:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found.",
        )

    thread_id = request.thread_id or f"inc-{incident_id}-{uuid4().hex[:8]}"
    execution = AgentExecution(
        incident_id=incident_id,
        thread_id=thread_id,
        current_node="start",
        status=AgentExecutionStatus.RUNNING,
        attempt_count=1,
        started_at=_utc_now(),
        state_snapshot={"incident_id": str(incident_id), "thread_id": thread_id},
    )
    session.add(execution)
    session.commit()
    session.refresh(execution)

    _update_incident_status(session, incident_id, IncidentStatus.INVESTIGATING)

    deps = custom_deps or _build_deps(app=app, session=session, execution_id=execution.id)
    graph = compile_incident_workflow(deps)
    config = {"configurable": {"thread_id": thread_id}}
    initial_state: WorkflowState = {
        "incident_id": str(incident_id),
        "thread_id": thread_id,
        "target_service": request.target_service or getattr(incident, "service_name", None),
        "regenerate_report": request.regenerate_report,
        "current_node": "start",
        "report_generated": False,
    }

    try:
        result = await graph.ainvoke(initial_state, config=config)
    except Exception as exc:
        execution.status = AgentExecutionStatus.FAILED
        execution.error_message = str(exc)
        execution.completed_at = _utc_now()
        session.add(execution)
        session.commit()
        session.refresh(execution)
        _update_incident_status(session, incident_id, IncidentStatus.FAILED)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Workflow failed during execution: {exc}",
        ) from exc

    interrupt_payload = _extract_interrupt_payload(result)
    if interrupt_payload is not None:
        execution.status = AgentExecutionStatus.PAUSED
        execution.current_node = "human_approval"
        execution.state_snapshot = _safe_snapshot(result)
        session.add(execution)
        session.commit()
        session.refresh(execution)
        incident = _update_incident_status(session, incident_id, IncidentStatus.AWAITING_APPROVAL)
    else:
        execution.status = AgentExecutionStatus.COMPLETED
        execution.current_node = str(result.get("current_node", "report"))
        execution.state_snapshot = _safe_snapshot(result)
        execution.completed_at = _utc_now()
        session.add(execution)
        session.commit()
        session.refresh(execution)
        incident = session.get(Incident, incident_id)

    return _to_workflow_response(execution, incident, result, interrupt_payload)


async def resume_incident_workflow(
    app: FastAPI,
    session: Session,
    incident_id: UUID,
    thread_id: str,
    request: WorkflowResumeRequest,
    custom_deps: WorkflowDependencies | None = None,
) -> WorkflowResponse:
    stmt = select(AgentExecution).where(
        AgentExecution.incident_id == incident_id,
        AgentExecution.thread_id == thread_id,
    )
    execution = session.exec(stmt).first()
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow execution for thread_id '{thread_id}' not found.",
        )

    if execution.status != AgentExecutionStatus.PAUSED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Workflow thread '{thread_id}' is not paused (current status: {execution.status}).",
        )

    execution.status = AgentExecutionStatus.RUNNING
    execution.attempt_count += 1
    session.add(execution)
    session.commit()
    session.refresh(execution)

    if request.decision == "approved":
        _update_incident_status(session, incident_id, IncidentStatus.REMEDIATING)

    deps = custom_deps or _build_deps(app=app, session=session, execution_id=execution.id)
    graph = compile_incident_workflow(deps)
    config = {"configurable": {"thread_id": thread_id}}
    resume_payload = {
        "decision": request.decision,
        "decided_by": request.decided_by,
        "comment": request.comment,
    }

    try:
        result = await graph.ainvoke(Command(resume=resume_payload), config=config)
    except Exception as exc:
        execution.status = AgentExecutionStatus.FAILED
        execution.error_message = str(exc)
        execution.completed_at = _utc_now()
        session.add(execution)
        session.commit()
        session.refresh(execution)
        _update_incident_status(session, incident_id, IncidentStatus.FAILED)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Workflow resume failed: {exc}",
        ) from exc

    interrupt_payload = _extract_interrupt_payload(result)
    if interrupt_payload is not None:
        execution.status = AgentExecutionStatus.PAUSED
        execution.current_node = "human_approval"
        execution.state_snapshot = _safe_snapshot(result)
        session.add(execution)
        session.commit()
        session.refresh(execution)
        incident = session.get(Incident, incident_id)
    else:
        execution.status = AgentExecutionStatus.COMPLETED
        execution.current_node = str(result.get("current_node", "report"))
        execution.state_snapshot = _safe_snapshot(result)
        execution.completed_at = _utc_now()
        session.add(execution)
        session.commit()
        session.refresh(execution)

        if request.decision == "rejected":
            incident = _update_incident_status(session, incident_id, IncidentStatus.REJECTED)
        elif result.get("execution_succeeded") and result.get("verification_passed"):
            incident = _update_incident_status(session, incident_id, IncidentStatus.RESOLVED)
        else:
            incident = _update_incident_status(session, incident_id, IncidentStatus.FAILED)

    return _to_workflow_response(execution, incident, result, interrupt_payload)


def list_incident_executions(session: Session, incident_id: UUID) -> list[AgentExecution]:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident {incident_id} not found.",
        )
    stmt = (
        select(AgentExecution)
        .where(AgentExecution.incident_id == incident_id)
        .order_by(desc(AgentExecution.started_at))
    )
    return list(session.exec(stmt).all())


def get_execution_by_thread(session: Session, thread_id: str) -> AgentExecution:
    stmt = select(AgentExecution).where(AgentExecution.thread_id == thread_id)
    execution = session.exec(stmt).first()
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow thread '{thread_id}' not found.",
        )
    return execution
