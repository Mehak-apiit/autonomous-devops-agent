from datetime import datetime
from typing import Any, Optional
from uuid import UUID
from pydantic import BaseModel, Field


class RemediationPlanResponse(BaseModel):
    id: UUID
    incident_id: UUID
    action_type: str
    target_service: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    risk_level: str
    requires_approval: bool
    rationale: str
    expected_outcome: str
    created_at: datetime

    model_config = {"from_attributes": True}


class HumanApprovalRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    reviewer: str = Field(..., min_length=2, max_length=100)
    comment: Optional[str] = Field(default=None, max_length=500)


class HumanApprovalResponse(BaseModel):
    id: UUID
    incident_id: UUID
    remediation_plan_id: UUID
    decision: str
    decided_by: Optional[str] = None
    comment: Optional[str] = None
    requested_at: datetime
    decided_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ExecutedActionResponse(BaseModel):
    id: UUID
    incident_id: UUID
    remediation_plan_id: Optional[UUID] = None
    tool_name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    status: str
    output: Any = None
    error_message: Optional[str] = None
    executed_at: datetime

    model_config = {"from_attributes": True}
