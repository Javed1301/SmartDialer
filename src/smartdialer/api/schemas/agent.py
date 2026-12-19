"""Pydantic schemas for Agent management."""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from smartdialer.domain.enums import AgentStatus


class AgentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    campaign_id: Optional[int] = None
    status: AgentStatus = AgentStatus.OFFLINE


class AgentStatusUpdate(BaseModel):
    status: AgentStatus


class AgentHeartbeatResponse(BaseModel):
    agent_id: int
    last_heartbeat_at: datetime
    status: AgentStatus


class AgentResponse(BaseModel):
    id: int
    name: str
    status: AgentStatus
    campaign_id: Optional[int]
    current_call_id: Optional[int]
    last_heartbeat_at: Optional[datetime]
    reserved_until: Optional[datetime]
    bridge_lease_expires_at: Optional[datetime]
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
