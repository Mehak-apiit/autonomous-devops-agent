import json
import os
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import UUID

from sqlmodel import Session, select

from app.models.incident import (
    ActionStatus,
    AgentExecution,
    ApprovalDecision,
    DiagnosticResult,
    ExecutedAction,
    HumanApproval,
    Incident,
    IncidentReport,
    RemediationPlan,
    RootCause,
)

VERIFY_TOOL_NAME = "verify_service_health"


class ReportAlreadyExistsError(Exception):
    """Raised when a report already exists and regenerate=False."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _enum_str(value: Any) -> str:
    return str(value.value) if isinstance(value, Enum) else str(value)


def _truncate(text: str, max_length: int) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."


def _build_timeline(
    incident: Incident,
    diagnostics: list[DiagnosticResult],
    root_causes: list[RootCause],
    plans: list[RemediationPlan],
    approvals: list[HumanApproval],
    actions: list[ExecutedAction],
    executions: list[AgentExecution],
) -> list[dict[str, Any]]:
    events: list[tuple[datetime, dict[str, Any]]] = []

    detected_at = _as_utc(incident.detected_at)
    events.append(
        (
            detected_at,
            {
                "timestamp": detected_at.isoformat(),
                "stage": "incident_detected",
                "status": _enum_str(incident.status),
                "detail": f"Incident detected on '{incident.service_name}' ({_enum_str(incident.severity)}): {incident.title}",
            },
        )
    )

    for diag in diagnostics:
        ts = _as_utc(diag.created_at)
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": "diagnostic",
                    "status": "succeeded" if diag.success else "failed",
                    "detail": diag.result_summary or f"Ran diagnostic tool '{diag.tool_name}'.",
                },
            )
        )

    for rc in root_causes:
        ts = _as_utc(rc.created_at)
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": "root_cause_analysis",
                    "status": "completed",
                    "detail": f"[{rc.category}] {rc.summary} (confidence: {rc.confidence:.2f})",
                },
            )
        )

    for plan in plans:
        ts = _as_utc(plan.created_at)
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": "remediation_plan",
                    "status": _enum_str(plan.risk_level),
                    "detail": f"Proposed '{plan.action_type}' on '{plan.target_service}': {plan.rationale}",
                },
            )
        )

    for approval in approvals:
        ts = _as_utc(approval.decided_at or approval.requested_at)
        reviewer = approval.decided_by or "unknown"
        note = f" — {approval.comment}" if approval.comment else ""
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": "human_approval",
                    "status": _enum_str(approval.decision),
                    "detail": f"Human decision '{_enum_str(approval.decision)}' by {reviewer}{note}",
                },
            )
        )

    for action in actions:
        ts = _as_utc(action.executed_at)
        stage = "verification" if action.tool_name == VERIFY_TOOL_NAME else "remediation_action"
        detail = f"Executed '{action.tool_name}' ({_enum_str(action.status)})"
        if action.error_message:
            detail += f": {action.error_message}"
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": stage,
                    "status": _enum_str(action.status),
                    "detail": detail,
                },
            )
        )

    for execution in executions:
        ts = _as_utc(execution.completed_at or execution.started_at)
        detail = f"Agent execution ({execution.current_node or 'graph'}) ended as {_enum_str(execution.status)}"
        if execution.error_message:
            detail += f": {execution.error_message}"
        events.append(
            (
                ts,
                {
                    "timestamp": ts.isoformat(),
                    "stage": "agent_execution",
                    "status": _enum_str(execution.status),
                    "detail": detail,
                },
            )
        )

    if incident.resolved_at is not None:
        resolved_ts = _as_utc(incident.resolved_at)
        events.append(
            (
                resolved_ts,
                {
                    "timestamp": resolved_ts.isoformat(),
                    "stage": "incident_resolved",
                    "status": "resolved",
                    "detail": f"Incident marked resolved on '{incident.service_name}'.",
                },
            )
        )

    events.sort(key=lambda item: item[0])
    return [item[1] for item in events]


def _build_actions_taken(actions: list[ExecutedAction]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for action in actions:
        records.append(
            {
                "tool_name": action.tool_name,
                "target_service": action.parameters.get("target_service"),
                "status": _enum_str(action.status),
                "output": action.output,
                "error_message": action.error_message,
                "executed_at": _as_utc(action.executed_at).isoformat(),
            }
        )
    return records


def _build_root_cause_summary(root_causes: list[RootCause]) -> str:
    if not root_causes:
        return "No root cause analysis recorded yet."
    latest = root_causes[0]
    evidence_count = len(latest.evidence) if isinstance(latest.evidence, list) else 0
    return _truncate(
        f"[{latest.category}] {latest.summary} (confidence: {latest.confidence:.2f}, evidence items: {evidence_count})",
        2000,
    )


def _build_verification_result(actions: list[ExecutedAction]) -> str:
    verify_actions = [a for a in actions if a.tool_name == VERIFY_TOOL_NAME]
    if not verify_actions:
        return "Not yet verified."

    latest = max(verify_actions, key=lambda a: _as_utc(a.executed_at))
    output = latest.output if isinstance(latest.output, dict) else {}
    attempts = output.get("attempts_used", "?")
    http_code = output.get("http_code")
    latency_ms = output.get("latency_ms")

    if latest.status == ActionStatus.SUCCEEDED or output.get("healthy") is True:
        return _truncate(
            f"Recovered: healthy (HTTP {http_code}, {latency_ms} ms, attempts: {attempts}).",
            1000,
        )

    reason = latest.error_message or f"HTTP {http_code}"
    return _truncate(
        f"Verification failed after {attempts} attempt(s): {reason}",
        1000,
    )


def _build_deterministic_summary(
    incident: Incident,
    root_cause_summary: str,
    plans: list[RemediationPlan],
    approvals: list[HumanApproval],
    actions: list[ExecutedAction],
    verification_result: str,
) -> str:
    status_str = _enum_str(incident.status)
    parts = [
        f"Incident '{incident.title}' impacted '{incident.service_name}' "
        f"(severity: {_enum_str(incident.severity)}, status: {status_str}).",
        f"Root cause: {root_cause_summary}",
    ]

    if plans:
        latest_plan = plans[0]
        parts.append(
            f"Latest remediation plan proposed '{latest_plan.action_type}' "
            f"(risk: {_enum_str(latest_plan.risk_level)})."
        )

    if approvals:
        latest_approval = approvals[0]
        parts.append(
            f"Human approval decision: {_enum_str(latest_approval.decision)} "
            f"by {latest_approval.decided_by or 'unknown'}."
        )

    non_verify_actions = [a for a in actions if a.tool_name != VERIFY_TOOL_NAME]
    if non_verify_actions:
        last_action = max(non_verify_actions, key=lambda a: _as_utc(a.executed_at))
        parts.append(
            f"Executed action '{last_action.tool_name}' finished with status '{_enum_str(last_action.status)}'."
        )

    parts.append(f"Verification: {verification_result}")

    if incident.resolved_at is not None:
        mttr_seconds = (_as_utc(incident.resolved_at) - _as_utc(incident.detected_at)).total_seconds()
        if mttr_seconds >= 0:
            parts.append(f"Resolution time (MTTR): {mttr_seconds:.1f}s.")

    return _truncate(" ".join(parts), 3000)


def _build_deterministic_recommendations(
    incident: Incident,
    root_causes: list[RootCause],
    approvals: list[HumanApproval],
    verification_result: str,
) -> list[str]:
    recs: list[str] = []
    status_str = _enum_str(incident.status)
    category = root_causes[0].category.lower() if root_causes else ""

    if "db" in category or "timeout" in category:
        recs.append("Review database connection pool sizing, timeouts, and retry backoff settings.")
    if "memory" in category:
        recs.append("Profile heap/memory usage and configure container memory alerts before OOM thresholds.")
    if "latency" in category:
        recs.append("Add latency percentile (p95/p99) alerts and inspect slow downstream dependencies.")
    if "error" in category or "crash" in category:
        recs.append("Inspect recent error logs and deploy regression tests covering the failing request path.")

    if approvals and approvals[0].decision == ApprovalDecision.REJECTED:
        recs.append("Document the rejection rationale and escalate for manual engineering investigation.")

    if "failed" in verification_result.lower() or status_str == "failed":
        recs.append("Keep automated restarts paused and inspect container logs manually before retrying.")
    elif "not yet verified" in verification_result.lower():
        recs.append("Run post-remediation health verification before closing the incident.")

    recs.append(
        f"Monitor '{incident.service_name}' metrics and error logs closely for the next 30 minutes."
    )

    # Deduplicate while preserving order
    unique_recs: list[str] = []
    for item in recs:
        if item not in unique_recs:
            unique_recs.append(_truncate(item, 300))
    return unique_recs[:8]


def _extract_json_object(raw_text: str) -> Optional[dict[str, Any]]:
    cleaned = (raw_text or "").strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _try_llm_summary(context_payload: dict[str, Any]) -> Optional[tuple[str, list[str]]]:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

    api_key: Optional[str] = None
    model_name: Optional[str] = None
    try:
        from app.core.config import settings

        api_key = getattr(settings, "groq_api_key", None) or getattr(settings, "GROQ_API_KEY", None)
        model_name = getattr(settings, "groq_model", None) or getattr(settings, "GROQ_MODEL", None)
    except Exception:
        pass

    api_key = api_key or os.getenv("GROQ_API_KEY")
    model_name = model_name or os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b"

    if not api_key or not str(api_key).strip():
        return None

    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_groq import ChatGroq

        llm = ChatGroq(
            model=model_name,
            api_key=str(api_key),
            temperature=0,
            timeout=15,
            max_retries=1,
        )
        system_prompt = (
            "You are an SRE post-incident report writer. "
            "Use ONLY the provided JSON evidence. Do not invent facts or commands. "
            "Return strict JSON with keys: "
            '{"executive_summary": "<concise paragraph>", "recommendations": ["<action 1>", "<action 2>"]}.'
        )
        response = llm.invoke(
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=json.dumps(context_payload, default=str)),
            ]
        )
        parsed = _extract_json_object(str(response.content))
        if not parsed:
            return None

        summary = parsed.get("executive_summary")
        recs = parsed.get("recommendations")
        if not isinstance(summary, str) or not summary.strip():
            return None
        if not isinstance(recs, list):
            return None

        clean_recs = [
            _truncate(item, 300)
            for item in recs
            if isinstance(item, str) and item.strip()
        ][:8]
        if not clean_recs:
            return None

        return _truncate(summary, 3000), clean_recs
    except Exception:
        return None


def generate_incident_report(
    session: Session,
    incident_id: UUID,
    use_llm: bool = True,
    regenerate: bool = True,
) -> tuple[IncidentReport, bool]:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    existing = session.exec(
        select(IncidentReport).where(IncidentReport.incident_id == incident_id)
    ).first()
    if existing is not None and not regenerate:
        raise ReportAlreadyExistsError(
            f"Report already exists for incident {incident_id}. Set regenerate=true to overwrite."
        )

    diagnostics = list(
        session.exec(
            select(DiagnosticResult)
            .where(DiagnosticResult.incident_id == incident_id)
            .order_by(DiagnosticResult.created_at.asc())
        ).all()
    )
    root_causes = list(
        session.exec(
            select(RootCause)
            .where(RootCause.incident_id == incident_id)
            .order_by(RootCause.created_at.desc())
        ).all()
    )
    plans = list(
        session.exec(
            select(RemediationPlan)
            .where(RemediationPlan.incident_id == incident_id)
            .order_by(RemediationPlan.created_at.desc())
        ).all()
    )
    approvals = list(
        session.exec(
            select(HumanApproval)
            .where(HumanApproval.incident_id == incident_id)
            .order_by(HumanApproval.requested_at.desc())
        ).all()
    )
    actions = list(
        session.exec(
            select(ExecutedAction)
            .where(ExecutedAction.incident_id == incident_id)
            .order_by(ExecutedAction.executed_at.asc())
        ).all()
    )
    executions = list(
        session.exec(
            select(AgentExecution)
            .where(AgentExecution.incident_id == incident_id)
            .order_by(AgentExecution.started_at.asc())
        ).all()
    )

    timeline = _build_timeline(
        incident=incident,
        diagnostics=diagnostics,
        root_causes=root_causes,
        plans=plans,
        approvals=approvals,
        actions=actions,
        executions=executions,
    )
    actions_taken = _build_actions_taken(actions)
    root_cause_summary = _build_root_cause_summary(root_causes)
    verification_result = _build_verification_result(actions)

    executive_summary = _build_deterministic_summary(
        incident=incident,
        root_cause_summary=root_cause_summary,
        plans=plans,
        approvals=approvals,
        actions=actions,
        verification_result=verification_result,
    )
    recommendations = _build_deterministic_recommendations(
        incident=incident,
        root_causes=root_causes,
        approvals=approvals,
        verification_result=verification_result,
    )

    if use_llm:
        llm_result = _try_llm_summary(
            {
                "incident": {
                    "title": incident.title,
                    "service_name": incident.service_name,
                    "severity": _enum_str(incident.severity),
                    "status": _enum_str(incident.status),
                    "detected_at": _as_utc(incident.detected_at).isoformat(),
                    "resolved_at": _as_utc(incident.resolved_at).isoformat() if incident.resolved_at else None,
                },
                "root_cause_summary": root_cause_summary,
                "verification_result": verification_result,
                "actions_taken": actions_taken,
                "timeline": timeline,
            }
        )
        if llm_result is not None:
            executive_summary, recommendations = llm_result

    now = _utc_now()
    if existing is not None:
        existing.executive_summary = executive_summary
        existing.timeline = timeline
        existing.root_cause_summary = root_cause_summary
        existing.actions_taken = actions_taken
        existing.verification_result = verification_result
        existing.recommendations = recommendations
        existing.generated_at = now
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing, False

    report = IncidentReport(
        incident_id=incident.id,
        executive_summary=executive_summary,
        timeline=timeline,
        root_cause_summary=root_cause_summary,
        actions_taken=actions_taken,
        verification_result=verification_result,
        recommendations=recommendations,
        generated_at=now,
    )
    session.add(report)
    session.commit()
    session.refresh(report)
    return report, True


def get_incident_report(session: Session, incident_id: UUID) -> Optional[IncidentReport]:
    incident = session.get(Incident, incident_id)
    if not incident:
        raise ValueError(f"Incident {incident_id} not found")

    return session.exec(
        select(IncidentReport).where(IncidentReport.incident_id == incident_id)
    ).first()
