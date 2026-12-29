from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import UUID, uuid4

from sqlalchemy import JSON, Column, DateTime, Enum as SAEnum
from sqlmodel import Field, Relationship, SQLModel


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def str_enum_col(
    enum_cls: type[Enum],
    *,
    nullable: bool = False,
    index: bool = False,
) -> Column:
    return Column(
        SAEnum(
            enum_cls,
            native_enum=False,
            create_constraint=False,
            length=50,
            values_callable=lambda e: [member.value for member in e],
        ),
        nullable=nullable,
        index=index,
    )


def tz_datetime_col(*, nullable: bool = False) -> Column:
    return Column(DateTime(timezone=True), nullable=nullable)


class IncidentSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(str, Enum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    AWAITING_APPROVAL = "awaiting_approval"
    REMEDIATING = "remediating"
    RESOLVED = "resolved"
    FAILED = "failed"
    REJECTED = "rejected"


class IncidentSource(str, Enum):
    MANUAL = "manual"
    ALERT = "alert"
    MONITOR = "monitor"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ApprovalDecision(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ActionStatus(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class AgentExecutionStatus(str, Enum):
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"


class Incident(SQLModel, table=True):
    __tablename__ = "incidents"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    title: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    service_name: str = Field(max_length=100, index=True)
    environment: str = Field(default="local-docker", max_length=50)
    severity: IncidentSeverity = Field(
        default=IncidentSeverity.MEDIUM,
        sa_column=str_enum_col(IncidentSeverity, index=True),
    )
    status: IncidentStatus = Field(
        default=IncidentStatus.OPEN,
        sa_column=str_enum_col(IncidentStatus, index=True),
    )
    source: IncidentSource = Field(
        default=IncidentSource.MANUAL,
        sa_column=str_enum_col(IncidentSource),
    )
    alert_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    detected_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )
    resolved_at: datetime | None = Field(
        default=None,
        sa_column=tz_datetime_col(nullable=True),
    )
    created_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )
    updated_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    diagnostics: list["DiagnosticResult"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    root_causes: list["RootCause"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    remediation_plans: list["RemediationPlan"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    approvals: list["HumanApproval"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    executed_actions: list["ExecutedAction"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    agent_executions: list["AgentExecution"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )
    report: Optional["IncidentReport"] = Relationship(
        back_populates="incident",
        sa_relationship_kwargs={"uselist": False, "cascade": "all, delete-orphan"},
    )


class DiagnosticResult(SQLModel, table=True):
    __tablename__ = "diagnostic_results"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    tool_name: str = Field(max_length=100, index=True)
    tool_input: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    result_summary: str = Field(default="", max_length=2000)
    raw_output: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    success: bool = Field(default=True)
    error_message: str | None = Field(default=None, max_length=2000)
    created_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    incident: Optional[Incident] = Relationship(back_populates="diagnostics")


class RootCause(SQLModel, table=True):
    __tablename__ = "root_causes"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    summary: str = Field(max_length=2000)
    category: str = Field(default="unknown", max_length=100, index=True)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    evidence: list[Any] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    created_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    incident: Optional[Incident] = Relationship(back_populates="root_causes")


class RemediationPlan(SQLModel, table=True):
    __tablename__ = "remediation_plans"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    action_type: str = Field(max_length=100)
    target_service: str = Field(max_length=100)
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    risk_level: RiskLevel = Field(
        default=RiskLevel.MEDIUM,
        sa_column=str_enum_col(RiskLevel),
    )
    requires_approval: bool = Field(default=True)
    rationale: str = Field(default="", max_length=2000)
    expected_outcome: str = Field(default="", max_length=1000)
    created_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    incident: Optional[Incident] = Relationship(back_populates="remediation_plans")
    approvals: list["HumanApproval"] = Relationship(back_populates="remediation_plan")
    executed_actions: list["ExecutedAction"] = Relationship(
        back_populates="remediation_plan"
    )


class HumanApproval(SQLModel, table=True):
    __tablename__ = "human_approvals"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    remediation_plan_id: UUID = Field(foreign_key="remediation_plans.id", index=True)
    decision: ApprovalDecision = Field(
        default=ApprovalDecision.PENDING,
        sa_column=str_enum_col(ApprovalDecision, index=True),
    )
    decided_by: str | None = Field(default=None, max_length=150)
    comment: str | None = Field(default=None, max_length=1000)
    requested_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )
    decided_at: datetime | None = Field(
        default=None,
        sa_column=tz_datetime_col(nullable=True),
    )

    incident: Optional[Incident] = Relationship(back_populates="approvals")
    remediation_plan: Optional[RemediationPlan] = Relationship(back_populates="approvals")


class ExecutedAction(SQLModel, table=True):
    __tablename__ = "executed_actions"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    remediation_plan_id: UUID = Field(foreign_key="remediation_plans.id", index=True)
    tool_name: str = Field(max_length=100)
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    status: ActionStatus = Field(
        default=ActionStatus.PENDING,
        sa_column=str_enum_col(ActionStatus, index=True),
    )
    output: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    error_message: str | None = Field(default=None, max_length=2000)
    executed_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    incident: Optional[Incident] = Relationship(back_populates="executed_actions")
    remediation_plan: Optional[RemediationPlan] = Relationship(
        back_populates="executed_actions"
    )


class AgentExecution(SQLModel, table=True):
    __tablename__ = "agent_executions"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", index=True)
    thread_id: str = Field(max_length=150, index=True)
    current_node: str | None = Field(default=None, max_length=100)
    status: AgentExecutionStatus = Field(
        default=AgentExecutionStatus.RUNNING,
        sa_column=str_enum_col(AgentExecutionStatus, index=True),
    )
    attempt_count: int = Field(default=0, ge=0)
    error_message: str | None = Field(default=None, max_length=2000)
    state_snapshot: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    started_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )
    completed_at: datetime | None = Field(
        default=None,
        sa_column=tz_datetime_col(nullable=True),
    )

    incident: Optional[Incident] = Relationship(back_populates="agent_executions")


class IncidentReport(SQLModel, table=True):
    __tablename__ = "incident_reports"

    id: UUID = Field(default_factory=uuid4, primary_key=True, index=True)
    incident_id: UUID = Field(foreign_key="incidents.id", unique=True, index=True)
    executive_summary: str = Field(max_length=3000)
    timeline: list[Any] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    root_cause_summary: str = Field(default="", max_length=2000)
    actions_taken: list[Any] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    verification_result: str = Field(default="", max_length=1000)
    recommendations: list[Any] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    generated_at: datetime = Field(
        default_factory=utc_now,
        sa_column=tz_datetime_col(),
    )

    incident: Optional[Incident] = Relationship(back_populates="report")
