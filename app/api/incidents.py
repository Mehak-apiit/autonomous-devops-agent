from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from app.core.database import get_session
from app.models.incident import Incident, IncidentSeverity, IncidentStatus, utc_now
from app.schemas.incident import IncidentCreate, IncidentRead, IncidentUpdate

router = APIRouter(prefix="/api/v1/incidents", tags=["Incidents"])


@router.post("", response_model=IncidentRead, status_code=status.HTTP_201_CREATED)
def create_incident(
    payload: IncidentCreate,
    session: Session = Depends(get_session),
) -> Incident:
    incident = Incident(**payload.model_dump())
    session.add(incident)
    session.commit()
    session.refresh(incident)
    return incident


@router.get("", response_model=list[IncidentRead])
def list_incidents(
    incident_status: IncidentStatus | None = Query(default=None, alias="status"),
    severity: IncidentSeverity | None = None,
    service_name: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
) -> list[Incident]:
    statement = select(Incident)
    if incident_status is not None:
        statement = statement.where(Incident.status == incident_status)
    if severity is not None:
        statement = statement.where(Incident.severity == severity)
    if service_name is not None:
        statement = statement.where(Incident.service_name == service_name)

    statement = statement.order_by(Incident.created_at.desc()).offset(offset).limit(limit)
    return list(session.exec(statement).all())


@router.get("/{incident_id}", response_model=IncidentRead)
def get_incident(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> Incident:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    return incident


@router.patch("/{incident_id}", response_model=IncidentRead)
def update_incident(
    incident_id: UUID,
    payload: IncidentUpdate,
    session: Session = Depends(get_session),
) -> Incident:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    for field_name, value in updates.items():
        setattr(incident, field_name, value)

    if "status" in updates:
        if updates["status"] == IncidentStatus.RESOLVED and incident.resolved_at is None:
            incident.resolved_at = utc_now()
        elif updates["status"] != IncidentStatus.RESOLVED:
            incident.resolved_at = None

    incident.updated_at = utc_now()
    session.add(incident)
    session.commit()
    session.refresh(incident)
    return incident


@router.delete("/{incident_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_incident(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> None:
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )
    session.delete(incident)
    session.commit()
