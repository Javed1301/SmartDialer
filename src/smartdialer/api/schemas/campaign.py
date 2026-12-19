"""Pydantic schemas for Campaign management."""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from smartdialer.domain.enums import CampaignStatus, DialingMode


class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    dialing_mode: DialingMode = DialingMode.PROGRESSIVE
    max_concurrent_calls: int = Field(default=10, ge=1, le=1000)
    target_abandonment_rate: float = Field(default=0.03, ge=0.0, le=0.20)
    max_attempts_per_borrower: int = Field(default=3, ge=1, le=20)
    cooldown_period_seconds: int = Field(default=3600, ge=0)
    provider_name: Optional[str] = "mock_a"


class CampaignResponse(BaseModel):
    id: int
    name: str
    status: CampaignStatus
    dialing_mode: DialingMode
    max_concurrent_calls: int
    target_abandonment_rate: float
    max_attempts_per_borrower: int
    cooldown_period_seconds: int
    provider_name: Optional[str]
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
