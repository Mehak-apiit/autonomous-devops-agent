from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.agent.investigation_graph import run_investigation
from app.core.config import get_settings
from app.core.database import get_session
from app.models.incident import (
    AgentExecution,
    AgentExecutionStatus,
    DiagnosticResult,
    Incident,
    IncidentStatus,
    RootCause,
    utc_now,
)
from app.schemas.diagnostic import DiagnosticResultRead
from app.schemas.investigation import (
    AgentExecutionRead,
    InvestigationRequest,
    InvestigationResponse,
    RootCauseRead,
)

router = APIRouter(prefix="/api/v1/incidents", tags=["Investigations"])
settings = get_settings()


@router.post(
    "/{incident_id}/investigate",
    response_model=InvestigationResponse,
    status_code=status.HTTP_200_OK,
)
def investigate_incident(
    incident_id: UUID,
    payload: InvestigationRequest | None = None,
    session: Session = Depends(get_session),
) -> InvestigationResponse:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    request_data = payload or InvestigationRequest()
    existing_runs = list(
        session.exec(
            select(AgentExecution).where(AgentExecution.incident_id == incident.id)
        ).all()
    )
    attempt_count = len(existing_runs) + 1
    thread_id = f"incident-{incident.id}-run-{attempt_count}"

    execution = AgentExecution(
        incident_id=incident.id,
        thread_id=thread_id,
        current_node="collect_diagnostics",
        status=AgentExecutionStatus.RUNNING,
        attempt_count=attempt_count,
        state_snapshot={"service_name": incident.service_name, "node_history": []},
    )
    session.add(execution)
    session.commit()
    session.refresh(execution)

    try:
        final_state = run_investigation(
            incident_id=str(incident.id),
            incident_title=incident.title,
            incident_description=incident.description,
            service_name=incident.service_name,
            severity=incident.severity.value,
            tail_lines=request_data.tail_lines,
            log_level=request_data.log_level,
            use_llm=request_data.use_llm,
        )
    except Exception as exc:
        execution.status = AgentExecutionStatus.FAILED
        execution.error_message = str(exc)[:2000]
        execution.completed_at = utc_now()
        incident.status = IncidentStatus.FAILED
        incident.resolved_at = None
        incident.updated_at = utc_now()
        session.add(execution)
        session.add(incident)
        session.commit()

        detail = f"Investigation failed: {exc}" if settings.debug else "Investigation workflow failed"
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)

    diagnostic_records: list[DiagnosticResult] = []
    for item in final_state.get("diagnostics", []):
        record = DiagnosticResult(
            incident_id=incident.id,
            tool_name=item["tool_name"],
            tool_input=item["tool_input"],
            result_summary=item["result_summary"],
            raw_output=item["raw_output"],
            success=item["success"],
            error_message=item["error_message"],
        )
        session.add(record)
        diagnostic_records.append(record)

    succeeded_tools = int(final_state.get("succeeded_tools", 0))
    failed_tools = int(final_state.get("failed_tools", 0))
    completed = (
        final_state.get("execution_status") == "completed"
        and bool(final_state.get("root_cause_summary"))
    )

    root_cause_record: RootCause | None = None
    if completed:
        root_cause_record = RootCause(
            incident_id=incident.id,
            summary=str(final_state["root_cause_summary"])[:2000],
            category=str(final_state.get("root_cause_category", "unknown"))[:100],
            confidence=float(final_state.get("root_cause_confidence", 0.0)),
            evidence=list(final_state.get("root_cause_evidence", [])),
        )
        session.add(root_cause_record)
        execution.status = AgentExecutionStatus.COMPLETED
        execution.error_message = None
        incident.status = IncidentStatus.INVESTIGATING
    else:
        execution.status = AgentExecutionStatus.FAILED
        execution.error_message = final_state.get("error_message")
        incident.status = IncidentStatus.FAILED

    execution.current_node = final_state.get("current_node")
    execution.completed_at = utc_now()
    execution.state_snapshot = {
        "service_name": incident.service_name,
        "node_history": final_state.get("node_history", []),
        "analysis_source": final_state.get("analysis_source"),
        "llm_warning": final_state.get("llm_warning"),
        "succeeded_tools": succeeded_tools,
        "failed_tools": failed_tools,
        "root_cause_category": final_state.get("root_cause_category"),
        "root_cause_confidence": final_state.get("root_cause_confidence"),
    }

    incident.resolved_at = None
    incident.updated_at = utc_now()

    session.add(execution)
    session.add(incident)
    session.commit()

    session.refresh(incident)
    session.refresh(execution)
    if root_cause_record is not None:
        session.refresh(root_cause_record)
    for record in diagnostic_records:
        session.refresh(record)

    return InvestigationResponse(
        incident_id=incident.id,
        service_name=incident.service_name,
        incident_status=incident.status,
        execution=AgentExecutionRead.model_validate(execution),
        analysis_source=final_state.get("analysis_source"),
        total_tools=len(diagnostic_records),
        succeeded_tools=succeeded_tools,
        failed_tools=failed_tools,
        root_cause=RootCauseRead.model_validate(root_cause_record) if root_cause_record else None,
        diagnostics=[DiagnosticResultRead.model_validate(record) for record in diagnostic_records],
    )


@router.get(
    "/{incident_id}/root-causes",
    response_model=list[RootCauseRead],
)
def list_incident_root_causes(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> list[RootCause]:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    statement = (
        select(RootCause)
        .where(RootCause.incident_id == incident_id)
        .order_by(RootCause.created_at.desc())
    )
    return list(session.exec(statement).all())


@router.get(
    "/{incident_id}/executions",
    response_model=list[AgentExecutionRead],
)
def list_incident_executions(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> list[AgentExecution]:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    statement = (
        select(AgentExecution)
        .where(AgentExecution.incident_id == incident_id)
        .order_by(AgentExecution.started_at.desc())
    )
    return list(session.exec(statement).all())
