from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class VerificationRequest(BaseModel):
    max_attempts: int = Field(default=3, ge=1, le=5)
    retry_delay_seconds: float = Field(default=0.5, ge=0.0, le=5.0)


class VerificationAttempt(BaseModel):
    attempt: int
    healthy: bool
    http_code: Optional[int] = None
    latency_ms: Optional[float] = None
    response_body: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    checked_at: datetime


class VerificationResponse(BaseModel):
    id: UUID
    incident_id: UUID
    remediation_plan_id: Optional[UUID] = None
    service_name: str
    healthy: bool
    attempts_used: int
    max_attempts: int
    http_code: Optional[int] = None
    latency_ms: Optional[float] = None
    incident_status: str
    resolved_at: Optional[datetime] = None
    attempts: list[VerificationAttempt]
    error_message: Optional[str] = None
    executed_at: datetime


class VerificationRecordResponse(BaseModel):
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
