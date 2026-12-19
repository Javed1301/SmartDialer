"""FastAPI router for bounded LangGraph agent investigations (zero direct dispatch)."""
import json
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.agentic.service import AgenticInvestigationService
from smartdialer.api.dependencies import get_agentic_service, get_db_session
from smartdialer.api.schemas.agentic import (
    AgenticStatusResponse,
    AgentInvestigationResponse,
    InvestigateRequest,
)
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.domain.models.agentic import AgentInvestigationRecord

router = APIRouter(prefix="/api/agentic", tags=["Agentic AI"])

_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)
_TRIGGER_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)


@router.get("/status", response_model=AgenticStatusResponse, status_code=status.HTTP_200_OK)
async def get_agentic_status(
    session: AsyncSession = Depends(get_db_session),
    service: AgenticInvestigationService = Depends(get_agentic_service),
    settings: Settings = Depends(get_settings),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> AgenticStatusResponse:
    total = (await session.execute(select(func.count(AgentInvestigationRecord.id)))).scalar_one()
    auto_cnt = (
        await session.execute(
            select(func.count(AgentInvestigationRecord.id)).where(
                AgentInvestigationRecord.disposition == "AUTO_TRIAGED"
            )
        )
    ).scalar_one()
    esc_cnt = (
        await session.execute(
            select(func.count(AgentInvestigationRecord.id)).where(
                AgentInvestigationRecord.disposition == "ESCALATED_HITL"
            )
        )
    ).scalar_one()

    eval_summary = None
    eval_path = os.path.join("tests", "evals", "latest_report.json")
    if os.path.exists(eval_path):
        try:
            with open(eval_path, "r", encoding="utf-8") as f:
                eval_summary = json.load(f)
        except Exception:
            eval_summary = None

    return AgenticStatusResponse(
        llm_provider=settings.llm_provider,
        langfuse_enabled=service.tracer.is_enabled,
        agent_sweep_running=service.is_running,
        total_investigations=total,
        auto_triaged_count=auto_cnt,
        escalated_count=esc_cnt,
        latest_eval_summary=eval_summary,
    )


@router.post("/investigate", response_model=AgentInvestigationResponse, status_code=status.HTTP_200_OK)
async def trigger_investigation(
    request: InvestigateRequest,
    service: AgenticInvestigationService = Depends(get_agentic_service),
    _user: AuthenticatedUser = Depends(_TRIGGER_ROLES),
) -> AgentInvestigationRecord:
    """Trigger a bounded, read-only LangGraph investigation for a campaign or system."""
    return await service.run_investigation(
        campaign_id=request.campaign_id,
        trigger_type="MANUAL",
    )


@router.get("/investigations", response_model=List[AgentInvestigationResponse], status_code=status.HTTP_200_OK)
async def list_investigations(
    campaign_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> List[AgentInvestigationRecord]:
    query = select(AgentInvestigationRecord).order_by(AgentInvestigationRecord.id.desc()).limit(limit)
    if campaign_id is not None:
        query = query.where(AgentInvestigationRecord.campaign_id == campaign_id)
    return list((await session.execute(query)).scalars().all())


@router.get("/investigations/{investigation_id}", response_model=AgentInvestigationResponse, status_code=status.HTTP_200_OK)
async def get_investigation(
    investigation_id: str,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> AgentInvestigationRecord:
    row = (
        await session.execute(
            select(AgentInvestigationRecord).where(
                AgentInvestigationRecord.investigation_id == investigation_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Investigation '{investigation_id}' not found.",
        )
    return row
