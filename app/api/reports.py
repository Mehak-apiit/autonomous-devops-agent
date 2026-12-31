from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session

from app.core.database import get_session
from app.schemas.reporting import IncidentReportResponse, ReportGenerateRequest
from app.services.reporting import (
    ReportAlreadyExistsError,
    generate_incident_report,
    get_incident_report,
)

router = APIRouter(prefix="/api/v1", tags=["reports"])


@router.post(
    "/incidents/{incident_id}/report",
    response_model=IncidentReportResponse,
)
def create_or_regenerate_report(
    incident_id: UUID,
    response: Response,
    payload: Optional[ReportGenerateRequest] = None,
    session: Session = Depends(get_session),
):
    cfg = payload or ReportGenerateRequest()
    try:
        report, created = generate_incident_report(
            session=session,
            incident_id=incident_id,
            use_llm=cfg.use_llm,
            regenerate=cfg.regenerate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ReportAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return report


@router.get(
    "/incidents/{incident_id}/report",
    response_model=IncidentReportResponse,
)
def fetch_incident_report(
    incident_id: UUID,
    session: Session = Depends(get_session),
):
    try:
        report = get_incident_report(session=session, incident_id=incident_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"Report not generated yet for incident {incident_id}.",
        )
    return report
