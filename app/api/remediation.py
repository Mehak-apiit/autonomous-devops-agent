from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session, select

from app.core.database import get_session
from app.models.incident import ExecutedAction, RemediationPlan
from app.schemas.remediation import (
    ExecutedActionResponse,
    HumanApprovalRequest,
    HumanApprovalResponse,
    RemediationPlanResponse,
)
from app.services.remediation import (
    create_remediation_plan,
    execute_remediation_plan,
    record_human_approval,
)

router = APIRouter(prefix="/api/v1", tags=["remediation"])


@router.post(
    "/incidents/{incident_id}/plan",
    response_model=RemediationPlanResponse,
    status_code=status.HTTP_201_CREATED,
)
def generate_plan(incident_id: UUID, session: Session = Depends(get_session)):
    try:
        return create_remediation_plan(session, incident_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get(
    "/incidents/{incident_id}/plans",
    response_model=list[RemediationPlanResponse],
)
def list_incident_plans(incident_id: UUID, session: Session = Depends(get_session)):
    return list(
        session.exec(
            select(RemediationPlan)
            .where(RemediationPlan.incident_id == incident_id)
        ).all()
    )


@router.post(
    "/remediation/plans/{plan_id}/approve",
    response_model=HumanApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def approve_or_reject_plan(
    plan_id: UUID,
    payload: HumanApprovalRequest,
    session: Session = Depends(get_session),
):
    try:
        return record_human_approval(
            session=session,
            plan_id=plan_id,
            decision=payload.decision,
            reviewer=payload.reviewer,
            comment=payload.comment,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post(
    "/remediation/plans/{plan_id}/execute",
    response_model=ExecutedActionResponse,
)
def execute_plan(plan_id: UUID, session: Session = Depends(get_session)):
    try:
        return execute_remediation_plan(session, plan_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.get(
    "/remediation/plans/{plan_id}/actions",
    response_model=list[ExecutedActionResponse],
)
def list_plan_actions(plan_id: UUID, session: Session = Depends(get_session)):
    return list(
        session.exec(
            select(ExecutedAction)
            .where(ExecutedAction.remediation_plan_id == plan_id)
        ).all()
    )
