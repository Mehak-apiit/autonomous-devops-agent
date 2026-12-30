from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.database import get_session
from app.mcp_server.client import collect_service_diagnostics_sync
from app.models.incident import DiagnosticResult, Incident, IncidentStatus, utc_now
from app.schemas.diagnostic import (
    DiagnosticResultRead,
    DiagnosticRunRequest,
    DiagnosticRunResponse,
)

router = APIRouter(prefix="/api/v1/incidents", tags=["Diagnostics"])
settings = get_settings()


@router.post(
    "/{incident_id}/diagnose",
    response_model=DiagnosticRunResponse,
    status_code=status.HTTP_200_OK,
)
def diagnose_incident(
    incident_id: UUID,
    payload: DiagnosticRunRequest | None = None,
    session: Session = Depends(get_session),
) -> DiagnosticRunResponse:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    request_data = payload or DiagnosticRunRequest()

    try:
        evidence_items = collect_service_diagnostics_sync(
            service_name=incident.service_name,
            tail_lines=request_data.tail_lines,
            log_level=request_data.log_level,
        )
    except Exception as exc:
        detail = f"MCP diagnostics failed: {exc}" if settings.debug else "Diagnostic service unavailable"
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=detail,
        )

    records: list[DiagnosticResult] = []
    for item in evidence_items:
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
        records.append(record)

    succeeded_count = sum(1 for record in records if record.success)
    failed_count = len(records) - succeeded_count

    incident.status = IncidentStatus.INVESTIGATING if succeeded_count > 0 else IncidentStatus.FAILED
    incident.resolved_at = None
    incident.updated_at = utc_now()
    session.add(incident)
    session.commit()

    session.refresh(incident)
    for record in records:
        session.refresh(record)

    return DiagnosticRunResponse(
        incident_id=incident.id,
        service_name=incident.service_name,
        incident_status=incident.status,
        total_tools=len(records),
        succeeded_tools=succeeded_count,
        failed_tools=failed_count,
        diagnostics=[DiagnosticResultRead.model_validate(record) for record in records],
    )


@router.get(
    "/{incident_id}/diagnostics",
    response_model=list[DiagnosticResultRead],
)
def list_incident_diagnostics(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> list[DiagnosticResult]:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    statement = (
        select(DiagnosticResult)
        .where(DiagnosticResult.incident_id == incident_id)
        .order_by(DiagnosticResult.created_at.asc())
    )
    return list(session.exec(statement).all())
