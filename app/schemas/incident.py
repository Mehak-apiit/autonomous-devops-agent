from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.incident import IncidentSeverity, IncidentSource, IncidentStatus


class IncidentCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=2000)
    service_name: str = Field(min_length=1, max_length=100)
    environment: str = Field(default="local-docker", min_length=1, max_length=50)
    severity: IncidentSeverity = IncidentSeverity.MEDIUM
    source: IncidentSource = IncidentSource.MANUAL
    alert_payload: dict[str, Any] = Field(default_factory=dict)


class IncidentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    severity: IncidentSeverity | None = None
    status: IncidentStatus | None = None


class IncidentRead(BaseModel):
    id: UUID
    title: str
    description: str
    service_name: str
    environment: str
    severity: IncidentSeverity
    status: IncidentStatus
    source: IncidentSource
    alert_payload: dict[str, Any]
    detected_at: datetime
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
