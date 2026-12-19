"""Agent management router."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_agent_presence, get_db_session
from smartdialer.api.schemas.agent import (
    AgentCreate,
    AgentHeartbeatResponse,
    AgentResponse,
    AgentStatusUpdate,
)
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.domain.enums import ACTIVE_CALL_STATUSES, AgentStatus
from smartdialer.domain.models import Agent, CallRecord, Campaign
from smartdialer.domain.state_machines.agent_fsm import AgentStateMachine
from smartdialer.infrastructure.redis import AgentPresenceStore

router = APIRouter(prefix="/api/agents", tags=["Agents"])

_WRITE_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)
_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)

PERMITTED_CLIENT_STATUSES = {
    AgentStatus.AVAILABLE,
    AgentStatus.PAUSED,
    AgentStatus.OFFLINE,
}


@router.post("", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
async def create_agent(
    agent_in: AgentCreate,
    session: AsyncSession = Depends(get_db_session),
    presence: AgentPresenceStore = Depends(get_agent_presence),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> Agent:
    """Register a new agent."""
    if agent_in.campaign_id:
        campaign = (
            await session.execute(
                select(Campaign).where(Campaign.id == agent_in.campaign_id)
            )
        ).scalar_one_or_none()
        if not campaign:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Campaign {agent_in.campaign_id} does not exist.",
            )

    agent = Agent(
        name=agent_in.name,
        campaign_id=agent_in.campaign_id,
        status=agent_in.status.value,
        last_heartbeat_at=datetime.now(timezone.utc),
        version=1,
    )
    session.add(agent)
    await session.commit()
    await session.refresh(agent)
    await presence.record_heartbeat(
        campaign_id=agent.campaign_id,
        agent_id=agent.id,
        status=agent.status,
        timestamp=agent.last_heartbeat_at,
    )
    return agent


@router.get("", response_model=List[AgentResponse])
async def list_agents(
    campaign_id: Optional[int] = None,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> List[Agent]:
    """List agents, optionally filtered by campaign."""
    query = select(Agent)
    if campaign_id is not None:
        query = query.where(Agent.campaign_id == campaign_id)
    query = query.order_by(Agent.id.asc())
    result = await session.execute(query)
    return list(result.scalars().all())


@router.get("/{agent_id}", response_model=AgentResponse)
async def get_agent(
    agent_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> Agent:
    """Get agent by ID."""
    agent = (
        await session.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent {agent_id} not found.",
        )
    return agent


@router.post("/{agent_id}/heartbeat", response_model=AgentHeartbeatResponse)
async def update_heartbeat(
    agent_id: int,
    session: AsyncSession = Depends(get_db_session),
    presence: AgentPresenceStore = Depends(get_agent_presence),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> AgentHeartbeatResponse:
    """Send agent heartbeat to renew freshness."""
    agent = (
        await session.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    now = datetime.now(timezone.utc)
    agent.last_heartbeat_at = now
    agent.version += 1
    await session.commit()
    await presence.record_heartbeat(
        campaign_id=agent.campaign_id,
        agent_id=agent.id,
        status=agent.status,
        timestamp=now,
    )
    return AgentHeartbeatResponse(
        agent_id=agent.id,
        last_heartbeat_at=now,
        status=AgentStatus(agent.status),
    )


@router.post("/{agent_id}/status", response_model=AgentResponse)
async def set_agent_status(
    agent_id: int,
    status_in: AgentStatusUpdate,
    session: AsyncSession = Depends(get_db_session),
    presence: AgentPresenceStore = Depends(get_agent_presence),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> Agent:
    """Update agent status with strict lifecycle safety and occupancy validation."""
    if status_in.status not in PERMITTED_CLIENT_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot manually set internal lifecycle state '{status_in.status.value}'. Permitted: AVAILABLE, PAUSED, OFFLINE.",
        )

    agent = (
        await session.execute(select(Agent).where(Agent.id == agent_id))
    ).scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    curr_status = AgentStatus(agent.status)
    if curr_status == status_in.status:
        return agent

    # Invariant: Cannot clear AGENT_OCCUPANCY_UNKNOWN via ordinary client API
    if curr_status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent is quarantined in AGENT_OCCUPANCY_UNKNOWN and requires authoritative recovery reconciliation.",
        )

    # Invariant: Cannot make an agent AVAILABLE (or clear occupancy) while occupied by an active/uncertain call
    if agent.current_call_id is not None:
        call = (
            await session.execute(
                select(CallRecord).where(CallRecord.id == agent.current_call_id)
            )
        ).scalar_one_or_none()
        if call and call.status in ACTIVE_CALL_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot transition agent status: agent is currently occupied by active call {agent.current_call_id} in status '{call.status}'.",
            )

    # Invariant: Strict transition validation via AgentStateMachine
    if not AgentStateMachine.can_transition(curr_status, status_in.status):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invalid agent state transition from '{curr_status.value}' to '{status_in.status.value}'.",
        )

    agent.status = status_in.status.value
    if status_in.status == AgentStatus.AVAILABLE:
        agent.current_call_id = None
        agent.reserved_until = None
    agent.version += 1
    await session.commit()
    await session.refresh(agent)
    await presence.update_status(
        campaign_id=agent.campaign_id,
        agent_id=agent.id,
        status=agent.status,
    )
    return agent


@router.get("/presence/{campaign_id}", status_code=status.HTTP_200_OK)
async def get_campaign_agent_presence(
    campaign_id: int,
    session: AsyncSession = Depends(get_db_session),
    presence: AgentPresenceStore = Depends(get_agent_presence),
    settings: Settings = Depends(get_settings),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> Dict[str, Any]:
    """Return fresh AVAILABLE agent count via Redis ZSET with automatic PostgreSQL fallback."""
    now = datetime.now(timezone.utc)
    timeout = settings.default_heartbeat_timeout_seconds
    redis_count = await presence.count_fresh_available(
        campaign_id=campaign_id,
        heartbeat_timeout_seconds=timeout,
        now=now,
    )
    if redis_count is not None:
        return {
            "campaign_id": campaign_id,
            "fresh_available_agents": redis_count,
            "source": "redis",
            "heartbeat_timeout_seconds": timeout,
        }

    cutoff = now - timedelta(seconds=timeout)
    db_count = (
        await session.execute(
            select(func.count(Agent.id)).where(
                Agent.campaign_id == campaign_id,
                Agent.status == AgentStatus.AVAILABLE.value,
                Agent.last_heartbeat_at >= cutoff,
            )
        )
    ).scalar_one()
    return {
        "campaign_id": campaign_id,
        "fresh_available_agents": db_count,
        "source": "database_fallback",
        "heartbeat_timeout_seconds": timeout,
    }
