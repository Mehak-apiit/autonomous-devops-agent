from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt


class WorkflowState(TypedDict, total=False):
    """Pure incident lifecycle ka shared LangGraph state."""

    incident_id: str
    thread_id: str
    target_service: str | None
    regenerate_report: bool

    # Tracking fields
    current_node: str
    error_message: str | None

    # Step outputs
    diagnostic_summary: dict[str, Any]
    rca_summary: dict[str, Any]
    plan_id: str | None
    plan_summary: dict[str, Any]

    # HITL Approval
    approval_decision: str | None
    decided_by: str | None
    approval_comment: str | None
    approval_result: dict[str, Any]

    # Execution, Verification, Reporting
    execution_succeeded: bool
    execution_result: dict[str, Any]
    verification_passed: bool
    verification_result: dict[str, Any]
    report_generated: bool
    report_result: dict[str, Any]


AsyncStep = Callable[[WorkflowState], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class WorkflowDependencies:
    """Har graph node ke actual async side-effects inject karne ke liye container."""

    diagnose: AsyncStep
    rca: AsyncStep
    plan: AsyncStep
    apply_approval: AsyncStep
    execute: AsyncStep
    verify: AsyncStep
    report: AsyncStep
    on_node_transition: Callable[[str, WorkflowState], Awaitable[None]] | None = None


def _build_workflow_graph(
    deps: WorkflowDependencies,
    checkpointer: BaseCheckpointSaver | None = None,
):
    """
    Unified LangGraph workflow:
    START -> diagnose -> rca -> plan -> human_approval (interrupt)
        |-- approved --> execute -> (succeeded ? verify : report) -> report -> END
        |-- rejected --> report -> END
    """

    async def _notify(node_name: str, state: WorkflowState) -> None:
        if deps.on_node_transition is not None:
            await deps.on_node_transition(node_name, state)

    async def diagnose_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.diagnose(state)
        update: dict[str, Any] = {
            "current_node": "diagnose",
            "diagnostic_summary": result,
            "error_message": None,
        }
        await _notify("diagnose", {**state, **update})
        return update

    async def rca_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.rca(state)
        update: dict[str, Any] = {
            "current_node": "rca",
            "rca_summary": result,
        }
        await _notify("rca", {**state, **update})
        return update

    async def plan_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.plan(state)
        plan_id = result.get("id") or result.get("plan_id")
        update: dict[str, Any] = {
            "current_node": "plan",
            "plan_id": str(plan_id) if plan_id is not None else None,
            "plan_summary": result,
        }
        await _notify("plan", {**state, **update})
        return update

    async def human_approval_node(state: WorkflowState) -> dict[str, Any]:
        """
        Yahan graph interrupt() par pause hoga.
        Resume par ye node top se re-run hoga, isliye interrupt() se pehle
        koi DB mutation ya API side-effect nahi rakha gaya hai.
        """
        plan_summary = state.get("plan_summary") or {}
        payload = {
            "message": "Human approval required before executing remediation plan.",
            "incident_id": state["incident_id"],
            "thread_id": state["thread_id"],
            "plan_id": state.get("plan_id"),
            "action_type": plan_summary.get("action_type"),
            "target_service": plan_summary.get("target_service"),
            "risk_level": plan_summary.get("risk_level"),
            "rationale": plan_summary.get("rationale"),
            "expected_outcome": plan_summary.get("expected_outcome"),
        }
        human_input = interrupt(payload)

        decision = str(human_input.get("decision", "rejected")).lower()
        decided_by = str(human_input.get("decided_by", "unknown"))
        comment = human_input.get("comment")

        approval_state: WorkflowState = {
            **state,
            "current_node": "human_approval",
            "approval_decision": decision,
            "decided_by": decided_by,
            "approval_comment": comment,
        }
        approval_result = await deps.apply_approval(approval_state)

        update: dict[str, Any] = {
            "current_node": "human_approval",
            "approval_decision": decision,
            "decided_by": decided_by,
            "approval_comment": comment,
            "approval_result": approval_result,
        }
        await _notify("human_approval", {**state, **update})
        return update

    async def execute_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.execute(state)
        status_val = str(result.get("status", "")).lower()
        succeeded = bool(result.get("succeeded", status_val == "succeeded"))
        update: dict[str, Any] = {
            "current_node": "execute",
            "execution_succeeded": succeeded,
            "execution_result": result,
            "error_message": None if succeeded else result.get("error_message"),
        }
        await _notify("execute", {**state, **update})
        return update

    async def verify_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.verify(state)
        passed = bool(
            result.get("passed")
            or result.get("verified")
            or str(result.get("status", "")).lower() in {"resolved", "healthy", "passed", "succeeded"}
        )
        update: dict[str, Any] = {
            "current_node": "verify",
            "verification_passed": passed,
            "verification_result": result,
        }
        await _notify("verify", {**state, **update})
        return update

    async def report_node(state: WorkflowState) -> dict[str, Any]:
        result = await deps.report(state)
        update: dict[str, Any] = {
            "current_node": "report",
            "report_generated": True,
            "report_result": result,
        }
        await _notify("report", {**state, **update})
        return update

    def route_after_approval(state: WorkflowState) -> str:
        if state.get("approval_decision") == "approved":
            return "execute"
        return "report"

    def route_after_execute(state: WorkflowState) -> str:
        if state.get("execution_succeeded"):
            return "verify"
        return "report"

    builder = StateGraph(WorkflowState)
    builder.add_node("diagnose", diagnose_node)
    builder.add_node("rca", rca_node)
    builder.add_node("plan", plan_node)
    builder.add_node("human_approval", human_approval_node)
    builder.add_node("execute", execute_node)
    builder.add_node("verify", verify_node)
    builder.add_node("report", report_node)

    builder.add_edge(START, "diagnose")
    builder.add_edge("diagnose", "rca")
    builder.add_edge("rca", "plan")
    builder.add_edge("plan", "human_approval")
    builder.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {"execute": "execute", "report": "report"},
    )
    builder.add_conditional_edges(
        "execute",
        route_after_execute,
        {"verify": "verify", "report": "report"},
    )
    builder.add_edge("verify", "report")
    builder.add_edge("report", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


# Singleton in-memory checkpointer taaki /start aur /resume ke beech graph state zinda rahe
from app.agent.checkpointer import get_shared_checkpointer


def get_default_checkpointer() -> BaseCheckpointSaver:
    return get_shared_checkpointer()


def compile_incident_workflow(
    deps: WorkflowDependencies,
    checkpointer: BaseCheckpointSaver | None = None,
):
    return _build_workflow_graph(
        deps=deps,
        checkpointer=checkpointer or get_shared_checkpointer(),
    )

