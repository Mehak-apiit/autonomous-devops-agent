import subprocess
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlmodel import Session, select

from app.models.incident import (
    ExecutedAction,
    HumanApproval,
    Incident,
    RemediationPlan,
    RootCause,
)

# Strictly allowlisted simulation containers ONLY
ALLOWED_SERVICES = frozenset({"sim-order-service", "sim-auth-service"})
ALLOWED_ACTIONS = frozenset({"restart_container", "monitor_only"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _choose_action(root_cause: Optional[RootCause], service_name: str) -> tuple[str, str, str]:
    """
    Returns (action_type, risk_level, summary) deterministically.
    """
    if service_name not in ALLOWED_SERVICES:
        return (
            "monitor_only",
            "low",
            f"Service '{service_name}' is not in the automated restart allowlist. Manual inspection required.",
        )

    cause_text = ""
    if root_cause:
        cause_text = f"{getattr(root_cause, 'category', '')} {getattr(root_cause, 'summary', '')}".lower()

    if any(
        k in cause_text
        for k in ("crash", "timeout", "db_timeout", "memory_leak", "error_spike", "high_latency", "unhealthy")
    ):
        return (
            "restart_container",
            "medium",
            f"Safely restart allowlisted container '{service_name}' to recover from detected fault.",
        )

    return (
        "monitor_only",
        "low",
        f"No critical fault requiring restart detected for '{service_name}'. Continue monitoring.",
    )


def create_remediation_plan(session: Session, incident_id: UUID) -> RemediationPlan:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    root_cause = session.exec(
        select(RootCause)
        .where(RootCause.incident_id == incident_id)
        .order_by(RootCause.created_at.desc())
    ).first()

    service_name = getattr(incident, "service_name", "unknown")
    action_type, risk_level, summary = _choose_action(root_cause, service_name)

    plan = RemediationPlan(
        incident_id=incident_id,
        action_type=action_type,
        target_service=service_name,
        parameters={},
        risk_level=risk_level,
        requires_approval=True,
        rationale=summary,
        expected_outcome=(
            f"Service '{service_name}' recovers to healthy state."
            if action_type == "restart_container"
            else f"No restart performed; continue monitoring '{service_name}'."
        ),
        created_at=_utc_now(),
    )
    session.add(plan)
    session.commit()
    session.refresh(plan)
    return plan


def record_human_approval(
    session: Session,
    plan_id: UUID,
    decision: str,
    reviewer: str,
    comment: Optional[str] = None,
) -> HumanApproval:
    plan = session.get(RemediationPlan, plan_id)
    if not plan:
        raise ValueError(f"RemediationPlan {plan_id} not found")

    if decision not in ("approved", "rejected"):
        raise ValueError("Decision must be 'approved' or 'rejected'")

    now = _utc_now()
    approval = HumanApproval(
        incident_id=plan.incident_id,
        remediation_plan_id=plan.id,
        decision=decision,
        decided_by=reviewer,
        comment=comment,
        requested_at=now,
        decided_at=now,
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    return approval


def execute_remediation_plan(session: Session, plan_id: UUID) -> ExecutedAction:
    plan = session.get(RemediationPlan, plan_id)
    if not plan:
        raise ValueError(f"RemediationPlan {plan_id} not found")

    # HITL Gate: Must have an approved decision
    approval = session.exec(
        select(HumanApproval)
        .where(HumanApproval.remediation_plan_id == plan_id)
        .order_by(HumanApproval.decided_at.desc())
    ).first()

    if not approval or not str(approval.decision).lower().endswith("approved"):
        raise PermissionError(
            f"Execution blocked: RemediationPlan {plan_id} has not been approved by a human."
        )

    # Allowlist check (Defense in depth)
    if plan.target_service not in ALLOWED_SERVICES:
        raise PermissionError(
            f"Safety block: Service '{plan.target_service}' is NOT allowlisted for automated actions."
        )

    if plan.action_type not in ALLOWED_ACTIONS:
        raise ValueError(f"Unsupported action_type: '{plan.action_type}'")

    if plan.action_type == "monitor_only":
        action = ExecutedAction(
            incident_id=plan.incident_id,
            remediation_plan_id=plan.id,
            tool_name=plan.action_type,
            parameters={"target_service": plan.target_service},
            status="succeeded",
            output={"message": "No container restart performed (monitor_only plan)."},
            error_message=None,
            executed_at=_utc_now(),
        )
        session.add(action)
        session.commit()
        session.refresh(action)
        return action

    # Safe Docker restart (shell=False, strict list args)
    try:
        proc = subprocess.run(
            ["docker", "restart", plan.target_service],
            shell=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            status = "succeeded"
            output = {"stdout": (proc.stdout or "").strip() or f"Restarted {plan.target_service}"}
            error_message = None
        else:
            status = "failed"
            output = {"stdout": (proc.stdout or "").strip()}
            error_message = (proc.stderr or "").strip() or f"Exit code {proc.returncode}"
    except Exception as exc:
        status = "failed"
        output = {}
        error_message = str(exc)

    action = ExecutedAction(
        incident_id=plan.incident_id,
        remediation_plan_id=plan.id,
        tool_name=plan.action_type,
        parameters={"target_service": plan.target_service},
        status=status,
        output=output,
        error_message=error_message,
        executed_at=_utc_now(),
    )
    session.add(action)
    session.commit()
    session.refresh(action)
    return action
