from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlmodel import Session

from app.core.database import get_session
from app.schemas.workflow import (
    AgentExecutionRead,
    WorkflowResponse,
    WorkflowResumeRequest,
    WorkflowStartRequest,
)
from app.services.workflow import (
    get_execution_by_thread,
    list_incident_executions,
    resume_incident_workflow,
    start_incident_workflow,
)

router = APIRouter(prefix="/api/v1/workflows", tags=["Workflows"])


@router.post(
    "/incidents/{incident_id}/start",
    response_model=WorkflowResponse,
    summary="Start unified LangGraph incident workflow",
)
async def start_workflow_endpoint(
    incident_id: UUID,
    payload: WorkflowStartRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> WorkflowResponse:
    return await start_incident_workflow(
        app=request.app,
        session=session,
        incident_id=incident_id,
        request=payload,
    )


@router.post(
    "/incidents/{incident_id}/resume",
    response_model=WorkflowResponse,
    summary="Resume a paused HITL workflow with approve/reject decision",
)
async def resume_workflow_endpoint(
    incident_id: UUID,
    payload: WorkflowResumeRequest,
    request: Request,
    thread_id: str = Query(..., min_length=3, max_length=120),
    session: Session = Depends(get_session),
) -> WorkflowResponse:
    return await resume_incident_workflow(
        app=request.app,
        session=session,
        incident_id=incident_id,
        thread_id=thread_id,
        request=payload,
    )


@router.get(
    "/incidents/{incident_id}/executions",
    response_model=list[AgentExecutionRead],
    summary="List all LangGraph workflow runs for an incident",
)
def list_executions_endpoint(
    incident_id: UUID,
    session: Session = Depends(get_session),
) -> list[AgentExecutionRead]:
    return list_incident_executions(session=session, incident_id=incident_id)


@router.get(
    "/executions/{thread_id}",
    response_model=AgentExecutionRead,
    summary="Get workflow execution audit record by thread_id",
)
def get_execution_endpoint(
    thread_id: str,
    session: Session = Depends(get_session),
) -> AgentExecutionRead:
    return get_execution_by_thread(session=session, thread_id=thread_id)
