"""Pydantic schemas for Human-in-the-Loop (HITL) approval queue endpoints."""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class ApprovalDecisionRequest(BaseModel):
    decision_note: Optional[str] = Field(default="", max_length=1000)


class ApprovalRequestResponse(BaseModel):
    approval_id: str
    investigation_id: str
    campaign_id: Optional[int]
    call_id: Optional[int]
    risk_level: str
    action_type: str
    proposed_payload_json: str
    rationale: str
    status: str
    decided_by: Optional[str]
    decision_note: Optional[str]
    decided_at: Optional[datetime]
    feedback_score: Optional[float]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ApprovalListResponse(BaseModel):
    items: List[ApprovalRequestResponse]
    total: int
    limit: int
    offset: int


class ApprovalDetailResponse(BaseModel):
    approval: ApprovalRequestResponse
    investigation_summary: Optional[str] = None
    investigation_mode: Optional[str] = None
    langfuse_trace_id: Optional[str] = None


class ApprovalStatsResponse(BaseModel):
    pending_count: int
    approved_count: int
    rejected_count: int
    auto_triaged_investigations: int
    escalated_investigations: int
    autonomous_ratio: float
