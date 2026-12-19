"""Pydantic schemas for Borrower management."""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from smartdialer.domain.enums import BorrowerStatus


class BorrowerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    phone_number: str = Field(..., min_length=3, max_length=32)
    campaign_id: int


class BorrowerResponse(BaseModel):
    id: int
    campaign_id: int
    name: str
    phone_number: str
    status: BorrowerStatus
    attempt_count: int
    last_attempt_at: Optional[datetime]
    cooldown_until: Optional[datetime]
    reserved_until: Optional[datetime]
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
