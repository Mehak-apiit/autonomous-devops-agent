from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from app.core.database import get_session
from app.schemas.verification import (
    VerificationRecordResponse,
    VerificationRequest,
    VerificationResponse,
)
from app.services.verification import (
    RemediationPlanRequiredError,
    list_verifications,
    verify_service_recovery,
)

router = APIRouter(prefix="/api/v1", tags=["verification"])


@router.post(
    "/incidents/{incident_id}/verify",
    response_model=VerificationResponse,
)
def verify_incident_recovery(
    incident_id: UUID,
    payload: Optional[VerificationRequest] = None,
    session: Session = Depends(get_session),
):
    cfg = payload or VerificationRequest()
    try:
        return verify_service_recovery(
            session=session,
            incident_id=incident_id,
            max_attempts=cfg.max_attempts,
            retry_delay_seconds=cfg.retry_delay_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RemediationPlanRequiredError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get(
    "/incidents/{incident_id}/verifications",
    response_model=list[VerificationRecordResponse],
)
def get_incident_verifications(
    incident_id: UUID,
    session: Session = Depends(get_session),
):
    try:
        return list_verifications(session=session, incident_id=incident_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
