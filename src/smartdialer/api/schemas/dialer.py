"""Pydantic schemas for Dialer execution and status."""
from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

from smartdialer.domain.enums import SafetyDecisionType


class DialerRunRequest(BaseModel):
    campaign_id: int
    overdial_multiplier: Optional[float] = None


class DialerRunResponse(BaseModel):
    campaign_id: int
    decision: SafetyDecisionType
    proposed_calls: int
    authorized_calls: int
    allocated_calls: int
    available_agents: int
    ringing_calls: int
    reason: str
    decision_timestamp: datetime
    allocated_call_ids: List[int] = Field(default_factory=list)


class DialerStatusResponse(BaseModel):
    status: str
    active_campaigns: int
    total_agents: int
    available_agents: int
    active_calls: int
    reconciliation_calls: int
    recovery_service_running: bool
