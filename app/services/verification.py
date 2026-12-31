import time
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import UUID

import httpx
from sqlmodel import Session, select

from app.models.incident import (
    ExecutedAction,
    Incident,
    RemediationPlan,
)

# Strictly allowlisted local simulation services ONLY
ALLOWED_SERVICE_URLS: dict[str, str] = {
    "sim-order-service": "http://127.0.0.1:8101",
    "sim-auth-service": "http://127.0.0.1:8102",
}

VERIFY_TOOL_NAME = "verify_service_health"
PROBE_TIMEOUT_SECONDS = 5.0
MAX_SLEEP_SECONDS = 5.0


class RemediationPlanRequiredError(Exception):
    """Raised when verification is requested before a remediation plan exists."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _is_healthy_response(http_code: int, body: Optional[dict[str, Any]]) -> bool:
    if http_code != 200:
        return False
    if not isinstance(body, dict):
        return True

    if "healthy" in body and body.get("healthy") is False:
        return False

    status_val = body.get("status")
    if status_val is not None and str(status_val).lower() not in ("ok", "healthy", "up"):
        return False

    state_val = body.get("state")
    if state_val is not None and str(state_val).lower() not in ("ok", "healthy", "running", "up"):
        return False

    fault_val = body.get("fault")
    if fault_val is not None and str(fault_val).lower() not in ("none", "healthy", ""):
        return False

    return True


def _match_status_member(current_status: Any, candidates: tuple[str, ...]) -> Optional[Any]:
    """
    Matches an existing Enum member on Incident.status without assuming unverified enum names.
    """
    if not isinstance(current_status, Enum):
        return None
    enum_cls = type(current_status)
    for member in enum_cls:
        if str(member.value).lower() in candidates:
            return member
    return None


def _status_to_str(status_value: Any) -> str:
    return str(status_value.value) if isinstance(status_value, Enum) else str(status_value)


def verify_service_recovery(
    session: Session,
    incident_id: UUID,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.5,
) -> dict[str, Any]:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    base_url = ALLOWED_SERVICE_URLS.get(incident.service_name)
    if base_url is None:
        raise PermissionError(
            f"Safety block: Service '{incident.service_name}' is NOT allowlisted for automated verification."
        )

    latest_plan = session.exec(
        select(RemediationPlan)
        .where(RemediationPlan.incident_id == incident_id)
        .order_by(RemediationPlan.created_at.desc())
    ).first()
    if latest_plan is None:
        raise RemediationPlanRequiredError(
            f"No remediation plan found for incident {incident_id}. Create a remediation plan before verifying recovery."
        )

    health_url = f"{base_url}/health"
    attempts: list[dict[str, Any]] = []
    overall_healthy = False
    last_http_code: Optional[int] = None
    last_latency_ms: Optional[float] = None
    last_error: Optional[str] = None

    for attempt_num in range(1, max_attempts + 1):
        started = time.perf_counter()
        checked_at = _utc_now()
        http_code: Optional[int] = None
        body: Optional[dict[str, Any]] = None
        error_text: Optional[str] = None
        attempt_healthy = False

        try:
            resp = httpx.get(health_url, timeout=PROBE_TIMEOUT_SECONDS)
            http_code = resp.status_code
            try:
                parsed = resp.json()
                body = parsed if isinstance(parsed, dict) else {"value": parsed}
            except ValueError:
                body = None

            attempt_healthy = _is_healthy_response(http_code, body)
            if not attempt_healthy:
                error_text = f"Unhealthy response (HTTP {http_code})"
        except Exception as exc:
            error_text = str(exc)

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        last_http_code = http_code
        last_latency_ms = latency_ms
        last_error = error_text

        attempts.append(
            {
                "attempt": attempt_num,
                "healthy": attempt_healthy,
                "http_code": http_code,
                "latency_ms": latency_ms,
                "response_body": body,
                "error": error_text,
                "checked_at": checked_at.isoformat(),
            }
        )

        if attempt_healthy:
            overall_healthy = True
            last_error = None
            break

        if attempt_num < max_attempts and retry_delay_seconds > 0:
            sleep_for = min(retry_delay_seconds * attempt_num, MAX_SLEEP_SECONDS)
            time.sleep(sleep_for)

    now = _utc_now()
    final_error = (
        None
        if overall_healthy
        else (last_error or f"Service '{incident.service_name}' failed health check after {len(attempts)} attempts.")
    )

    action = ExecutedAction(
        incident_id=incident.id,
        remediation_plan_id=latest_plan.id,
        tool_name=VERIFY_TOOL_NAME,
        parameters={
            "target_service": incident.service_name,
            "url": health_url,
            "max_attempts": max_attempts,
            "retry_delay_seconds": retry_delay_seconds,
        },
        status="succeeded" if overall_healthy else "failed",
        output={
            "service_name": incident.service_name,
            "healthy": overall_healthy,
            "attempts_used": len(attempts),
            "max_attempts": max_attempts,
            "http_code": last_http_code,
            "latency_ms": last_latency_ms,
            "attempts": attempts,
        },
        error_message=final_error,
        executed_at=now,
    )

    if overall_healthy:
        resolved_member = _match_status_member(incident.status, ("resolved",))
        if resolved_member is not None:
            incident.status = resolved_member
        incident.resolved_at = now
    else:
        failed_member = _match_status_member(
            incident.status,
            ("remediation_failed", "failed", "escalated"),
        )
        if failed_member is not None:
            incident.status = failed_member

    incident.updated_at = now

    session.add(action)
    session.add(incident)
    session.commit()
    session.refresh(action)
    session.refresh(incident)

    return {
        "id": action.id,
        "incident_id": incident.id,
        "remediation_plan_id": action.remediation_plan_id,
        "service_name": incident.service_name,
        "healthy": overall_healthy,
        "attempts_used": len(attempts),
        "max_attempts": max_attempts,
        "http_code": last_http_code,
        "latency_ms": last_latency_ms,
        "incident_status": _status_to_str(incident.status),
        "resolved_at": incident.resolved_at,
        "attempts": attempts,
        "error_message": final_error,
        "executed_at": action.executed_at,
    }


def list_verifications(session: Session, incident_id: UUID) -> list[ExecutedAction]:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    return list(
        session.exec(
            select(ExecutedAction)
            .where(
                ExecutedAction.incident_id == incident_id,
                ExecutedAction.tool_name == VERIFY_TOOL_NAME,
            )
            .order_by(ExecutedAction.executed_at.desc())
        ).all()
    )
