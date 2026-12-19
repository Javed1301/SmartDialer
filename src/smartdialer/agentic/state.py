"""Structured output schemas and LangGraph state definitions for bounded investigations."""
from typing import Any, Dict, List, Literal, Optional, TypedDict

from pydantic import BaseModel, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
AllowedActionType = Literal[
    "NO_ACTION",
    "ACKNOWLEDGE_ALERT",
    "INVESTIGATE_RECONCILIATION",
    "PAUSE_CAMPAIGN_PROPOSAL",
    "CHECK_PROVIDER_HEALTH",
]


class InvestigationReport(BaseModel):
    """Structured output produced by LLM or deterministic fallback synthesizer."""

    risk_level: RiskLevel = Field(description="Assessed operational risk severity.")
    summary: str = Field(max_length=500, description="Concise 1-2 sentence incident summary.")
    root_cause: str = Field(max_length=1500, description="Evidence-backed root cause analysis.")
    recommended_action: str = Field(max_length=500, description="Advisory next step for operator.")
    action_type: AllowedActionType = Field(
        default="NO_ACTION",
        description="Allowlisted advisory action category (never auto-executed).",
    )
    referenced_call_ids: List[int] = Field(
        default_factory=list,
        description="Call IDs observed in tool outputs; must never be invented.",
    )
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    is_executable: bool = Field(
        default=False,
        description="Always False: agents have zero direct operational authority.",
    )


class InvestigationState(TypedDict, total=False):
    """LangGraph StateGraph shared state passed across nodes."""

    investigation_id: str
    thread_id: str
    campaign_id: Optional[int]
    trigger_type: str
    correlation_id: str
    trace_id: Optional[str]

    # Gathered read-only evidence
    telemetry_summary: Dict[str, Any]
    rule_findings: List[Dict[str, Any]]
    reconciliation_cases: List[Dict[str, Any]]
    provider_health: Dict[str, Any]
    ml_drift: Dict[str, Any]
    prior_investigations: List[Dict[str, Any]]

    # Tool-calling loop state
    tool_steps_taken: int
    max_tool_steps: int
    pending_tools: List[str]
    tool_outputs: Dict[str, Any]
    observed_call_ids: List[int]

    # Synthesis & Guardrails
    report: Dict[str, Any]
    mode: str  # LLM | DETERMINISTIC_FALLBACK
    model_name: str
    token_usage: Dict[str, int]
    guardrail_violations: List[str]
    guardrail_passed: bool

    # Routing & HITL
    disposition: str  # AUTO_TRIAGED | ESCALATED_HITL
    approval_id: Optional[str]
