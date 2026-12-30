from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.analysis import analyze_root_cause_with_fallback, build_evidence_digest
from app.core.config import get_settings
from app.mcp_server.client import collect_service_diagnostics_sync


class InvestigationState(TypedDict, total=False):
    incident_id: str
    incident_title: str
    incident_description: str
    service_name: str
    severity: str
    tail_lines: int
    log_level: str | None
    use_llm: bool
    diagnostics: list[dict[str, Any]]
    succeeded_tools: int
    failed_tools: int
    evidence_digest: str
    analysis_source: str
    llm_warning: str | None
    root_cause_summary: str
    root_cause_category: str
    root_cause_confidence: float
    root_cause_evidence: list[str]
    current_node: str
    execution_status: str
    error_message: str | None
    node_history: list[str]


def collect_diagnostics_node(state: InvestigationState) -> dict[str, Any]:
    history = list(state.get("node_history", [])) + ["collect_diagnostics"]
    try:
        results = collect_service_diagnostics_sync(
            service_name=state["service_name"],
            tail_lines=state.get("tail_lines", 50),
            log_level=state.get("log_level"),
        )
    except Exception as exc:
        return {
            "diagnostics": [],
            "succeeded_tools": 0,
            "failed_tools": 0,
            "error_message": f"MCP diagnostics failed: {exc}"[:2000],
            "current_node": "collect_diagnostics",
            "node_history": history,
        }

    succeeded = sum(1 for item in results if item.get("success"))
    failed = len(results) - succeeded
    error_message: str | None = None
    if succeeded == 0:
        first_error = next(
            (item.get("error_message") for item in results if item.get("error_message")),
            "All diagnostic tools failed",
        )
        error_message = f"All diagnostic tools failed: {first_error}"[:2000]

    return {
        "diagnostics": results,
        "succeeded_tools": succeeded,
        "failed_tools": failed,
        "error_message": error_message,
        "current_node": "collect_diagnostics",
        "node_history": history,
    }


def route_after_diagnostics(state: InvestigationState) -> str:
    if state.get("error_message") or state.get("succeeded_tools", 0) == 0:
        return "record_failure"
    return "analyze_root_cause"


def analyze_root_cause_node(state: InvestigationState) -> dict[str, Any]:
    settings = get_settings()
    history = list(state.get("node_history", [])) + ["analyze_root_cause"]
    diagnostics = state.get("diagnostics", [])

    digest = build_evidence_digest(
        incident_title=state.get("incident_title", ""),
        incident_description=state.get("incident_description", ""),
        service_name=state["service_name"],
        severity=state.get("severity", "medium"),
        diagnostics=diagnostics,
    )

    draft, source, warning = analyze_root_cause_with_fallback(
        service_name=state["service_name"],
        diagnostics=diagnostics,
        evidence_digest=digest,
        groq_api_key=settings.groq_api_key,
        groq_model=settings.groq_model,
        use_llm=state.get("use_llm", True),
    )

    return {
        "evidence_digest": digest,
        "analysis_source": source,
        "llm_warning": warning,
        "root_cause_summary": draft.summary,
        "root_cause_category": draft.category,
        "root_cause_confidence": draft.confidence,
        "root_cause_evidence": draft.evidence,
        "current_node": "analyze_root_cause",
        "node_history": history,
    }


def record_failure_node(state: InvestigationState) -> dict[str, Any]:
    history = list(state.get("node_history", [])) + ["record_failure"]
    return {
        "execution_status": "failed",
        "current_node": "record_failure",
        "node_history": history,
    }


def finalize_investigation_node(state: InvestigationState) -> dict[str, Any]:
    history = list(state.get("node_history", [])) + ["finalize_investigation"]
    return {
        "execution_status": "completed",
        "current_node": "finalize_investigation",
        "node_history": history,
    }


def build_investigation_graph():
    workflow = StateGraph(InvestigationState)

    workflow.add_node("collect_diagnostics", collect_diagnostics_node)
    workflow.add_node("analyze_root_cause", analyze_root_cause_node)
    workflow.add_node("record_failure", record_failure_node)
    workflow.add_node("finalize_investigation", finalize_investigation_node)

    workflow.add_edge(START, "collect_diagnostics")
    workflow.add_conditional_edges(
        "collect_diagnostics",
        route_after_diagnostics,
        {
            "analyze_root_cause": "analyze_root_cause",
            "record_failure": "record_failure",
        },
    )
    workflow.add_edge("analyze_root_cause", "finalize_investigation")
    workflow.add_edge("finalize_investigation", END)
    workflow.add_edge("record_failure", END)

    return workflow.compile()


investigation_graph = build_investigation_graph()


def run_investigation(
    *,
    incident_id: str,
    incident_title: str,
    incident_description: str,
    service_name: str,
    severity: str,
    tail_lines: int = 50,
    log_level: str | None = None,
    use_llm: bool = True,
) -> InvestigationState:
    initial_state: InvestigationState = {
        "incident_id": incident_id,
        "incident_title": incident_title,
        "incident_description": incident_description,
        "service_name": service_name,
        "severity": severity,
        "tail_lines": tail_lines,
        "log_level": log_level,
        "use_llm": use_llm,
        "node_history": [],
    }
    return investigation_graph.invoke(initial_state)
