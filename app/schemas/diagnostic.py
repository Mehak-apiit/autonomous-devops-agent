from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.incident import IncidentStatus


class DiagnosticRunRequest(BaseModel):
    tail_lines: int = Field(default=50, ge=1, le=200)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = None

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip().upper()
            return cleaned if cleaned else None
        return value


class DiagnosticResultRead(BaseModel):
    id: UUID
    incident_id: UUID
    tool_name: str
    tool_input: dict[str, Any]
    result_summary: str
    raw_output: dict[str, Any]
    success: bool
    error_message: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DiagnosticRunResponse(BaseModel):
    incident_id: UUID
    service_name: str
    incident_status: IncidentStatus
    total_tools: int
    succeeded_tools: int
    failed_tools: int
    diagnostics: list[DiagnosticResultRead]
