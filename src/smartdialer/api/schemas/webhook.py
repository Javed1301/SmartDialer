"""Pydantic schemas for telecom provider webhook ingestion."""
from datetime import datetime
from typing import Optional, Dict, Any, Union
from pydantic import BaseModel, Field, ConfigDict


class WebhookEventPayload(BaseModel):
    """Schema for validating inbound carrier webhook payloads."""
    model_config = ConfigDict(extra="allow")

    event_id: Optional[str] = None
    provider_event_id: Optional[str] = None
    call_id: Optional[Union[str, int]] = None
    provider_call_id: Optional[str] = None
    call_sid: Optional[str] = None
    event_type: str = Field(..., min_length=1)
    status: Optional[str] = None
    sequence_number: Optional[int] = None
    timestamp: Optional[Union[str, float, int]] = None
    duration: Optional[float] = None
    talk_time: Optional[float] = None
    reason: Optional[str] = None
    failure_reason: Optional[str] = None
    error_message: Optional[str] = None
    idempotency_key: Optional[str] = None


class WebhookIngestResponse(BaseModel):
    status: str
    outcome: str
    applied: bool
    event_id: Optional[int] = None
    call_id: Optional[int] = None
    previous_status: Optional[str] = None
    new_status: Optional[str] = None
    message: str = ""
