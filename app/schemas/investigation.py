from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.incident import AgentExecutionStatus, IncidentStatus
from app.schemas.diagnostic import DiagnosticResultRead


class InvestigationRequest(BaseModel):
    tail_lines: int = Field(default=50, ge=1, le=200)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = None
    use_llm: bool = Field(
        default=True,
        description="Use Groq LLM when GROQ_API_KEY is set; otherwise fall back to deterministic analysis.",
    )

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip().upper()
            return cleaned if cleaned else None
        return value


class RootCauseRead(BaseModel):
    id: UUID
    incident_id: UUID
    summary: str
    category: str
    confidence: float
    evidence: list[Any]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentExecutionRead(BaseModel):
    id: UUID
    incident_id: UUID
    thread_id: str
    current_node: str | None
    status: AgentExecutionStatus
    attempt_count: int
    error_message: str | None
    state_snapshot: dict[str, Any]
    started_at: datetime
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class InvestigationResponse(BaseModel):
    incident_id: UUID
    service_name: str
    incident_status: IncidentStatus
    execution: AgentExecutionRead
    analysis_source: str | None
    total_tools: int
    succeeded_tools: int
    failed_tools: int
    root_cause: RootCauseRead | None
    diagnostics: list[DiagnosticResultRead]
