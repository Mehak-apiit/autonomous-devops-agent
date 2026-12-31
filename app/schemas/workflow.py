from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.incident import AgentExecutionStatus, IncidentStatus


class WorkflowStartRequest(BaseModel):
    """Incident workflow start karne ke liye optional parameters."""

    # Agar service diagnose/plan ke liye override karni ho to bhej sakte hain
    target_service: str | None = Field(default=None, max_length=120)
    # Report already exist kare to overwrite karna hai ya nahi
    regenerate_report: bool = True
    # Custom thread_id pass na ho to server auto-generate karega
    thread_id: str | None = Field(default=None, min_length=3, max_length=120)


class WorkflowResumeRequest(BaseModel):
    """Paused HITL workflow ko resume karne ka payload."""

    decision: Literal["approved", "rejected"]
    decided_by: str = Field(min_length=1, max_length=120)
    comment: str | None = Field(default=None, max_length=1000)


class WorkflowResponse(BaseModel):
    """Start aur resume dono endpoints ka unified response."""

    execution_id: UUID
    incident_id: UUID
    thread_id: str
    status: AgentExecutionStatus
    incident_status: IncidentStatus | None = None
    current_node: str
    paused_for_approval: bool = False
    interrupt_payload: dict[str, Any] | None = None
    plan_id: UUID | None = None
    approval_decision: str | None = None
    execution_succeeded: bool | None = None
    verification_passed: bool | None = None
    report_generated: bool = False
    attempt_count: int = 1
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class AgentExecutionRead(BaseModel):
    """agent_executions table ka read schema."""

    id: UUID
    incident_id: UUID
    thread_id: str
    current_node: str
    status: AgentExecutionStatus
    attempt_count: int
    error_message: str | None = None
    state_snapshot: dict[str, Any] | None = None
    started_at: datetime
    completed_at: datetime | None = None
