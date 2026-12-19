"""Pydantic schemas for live call activity inspection (PII-masked)."""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class CallActivityResponse(BaseModel):
    id: int
    campaign_id: int
    agent_id: Optional[int]
    borrower_id: int
    borrower_name_masked: str
    borrower_phone_masked: str
    borrower_attempt_count: int
    provider_name: Optional[str]
    provider_call_id: Optional[str]
    status: str
    failure_reason: Optional[str]
    dispatched_at: Optional[datetime]
    initiated_at: Optional[datetime]
    answered_at: Optional[datetime]
    completed_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CallListResponse(BaseModel):
    items: List[CallActivityResponse]
    total: int
    limit: int
    offset: int
