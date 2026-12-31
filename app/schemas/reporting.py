from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class ReportGenerateRequest(BaseModel):
    use_llm: bool = Field(default=True)
    regenerate: bool = Field(default=True)


class IncidentReportResponse(BaseModel):
    id: UUID
    incident_id: UUID
    executive_summary: str
    timeline: list[Any] = Field(default_factory=list)
    root_cause_summary: str
    actions_taken: list[Any] = Field(default_factory=list)
    verification_result: str
    recommendations: list[Any] = Field(default_factory=list)
    generated_at: datetime

    model_config = {"from_attributes": True}
