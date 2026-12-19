"""Pydantic schemas for LangGraph agentic investigation endpoints."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict


class InvestigateRequest(BaseModel):
    campaign_id: Optional[int] = None


class AgentInvestigationResponse(BaseModel):
    investigation_id: str
    thread_id: str
    campaign_id: Optional[int]
    trigger_type: str
    mode: str
    model_name: str
    langfuse_trace_id: Optional[str]
    risk_level: str
    disposition: str
    summary: str
    root_cause: str
    recommended_action: str
    referenced_call_ids_json: str
    confidence: float
    latency_ms: float
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgenticStatusResponse(BaseModel):
    llm_provider: str
    langfuse_enabled: bool
    agent_sweep_running: bool
    total_investigations: int
    auto_triaged_count: int
    escalated_count: int
    latest_eval_summary: Optional[Dict[str, Any]] = None
