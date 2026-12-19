"""Provider-agnostic LLM client supporting Gemini, OpenAI, Anthropic, and deterministic fallback."""
import asyncio
from dataclasses import dataclass
import logging
import time
from typing import Any, Dict, List, Optional

from smartdialer.agentic.state import InvestigationReport
from smartdialer.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LLMCallResult:
    report: InvestigationReport
    mode: str  # LLM | DETERMINISTIC_FALLBACK
    model_name: str
    latency_ms: float
    token_usage: Dict[str, int]
    fallback_reason: Optional[str] = None


def build_deterministic_report(context: Dict[str, Any]) -> InvestigationReport:
    """
    Rule-grounded deterministic synthesizer used whenever LLM credentials are absent,
    timed out, rate-limited, or disabled.
    """
    findings: List[Dict[str, Any]] = context.get("rule_findings") or []
    recon_cases: List[Dict[str, Any]] = context.get("reconciliation_cases") or []
    providers: Dict[str, Any] = context.get("provider_health") or {}
    ml_drift: Dict[str, Any] = context.get("ml_drift") or {}

    observed_ids = sorted(
        {int(c["call_id"]) for c in recon_cases if c.get("call_id") is not None}
    )

    severities = [str(f.get("severity", "INFO")).upper() for f in findings]
    open_circuits = [
        name for name, st in (providers.get("circuit_states") or {}).items() if st == "OPEN"
    ]
    is_drifted = bool(ml_drift.get("is_drifted", False))
    escalated_cases = [c for c in recon_cases if c.get("is_escalated")]

    if "CRITICAL" in severities or escalated_cases or open_circuits:
        risk = "CRITICAL"
    elif "HIGH" in severities or len(recon_cases) > 0:
        risk = "HIGH"
    elif "WARNING" in severities or is_drifted:
        risk = "MEDIUM"
    else:
        risk = "LOW"

    reasons: List[str] = []
    if open_circuits:
        reasons.append(f"Carrier circuit breaker OPEN for {', '.join(open_circuits)}.")
    if escalated_cases:
        reasons.append(
            f"{len(escalated_cases)} contradictory/escalated reconciliation call(s) require operator CDR verification."
        )
    elif recon_cases:
        reasons.append(f"{len(recon_cases)} unresolved call(s) awaiting carrier reconciliation.")
    if is_drifted:
        reasons.append(f"ML drift detected ({ml_drift.get('reason')}); EWMA fallback active.")
    for f in findings[:3]:
        reasons.append(f"{f.get('code')}: {f.get('title')}")

    if risk == "LOW":
        return InvestigationReport(
            risk_level="LOW",
            summary="Campaign telemetry, provider circuits, and safety invariants are nominal.",
            root_cause="All 5 deterministic supervisory checks and ML calibration metrics are within healthy thresholds.",
            recommended_action="No operator intervention required; continue standard monitoring.",
            action_type="NO_ACTION",
            referenced_call_ids=[],
            confidence=0.95,
            is_executable=False,
        )

    if escalated_cases or recon_cases:
        action_type = "INVESTIGATE_RECONCILIATION"
        rec_action = "Inspect carrier CDRs for referenced call IDs before releasing quarantined agents."
    elif open_circuits:
        action_type = "CHECK_PROVIDER_HEALTH"
        rec_action = "Verify carrier endpoint availability and consider pausing affected campaign until circuit recovers."
    elif is_drifted:
        action_type = "ACKNOWLEDGE_ALERT"
        rec_action = "Review ML drift metrics; EWMA fallback is protecting pacing automatically."
    else:
        action_type = "PAUSE_CAMPAIGN_PROPOSAL" if risk == "CRITICAL" else "ACKNOWLEDGE_ALERT"
        rec_action = "Review supervisory findings and confirm campaign safety parameters."

    return InvestigationReport(
        risk_level=risk,  # type: ignore[arg-type]
        summary=f"[{risk}] " + (" ".join(reasons[:2])[:460] or "Operational anomaly detected."),
        root_cause=" ".join(reasons)[:1450] or "Supervisory anomaly detected.",
        recommended_action=rec_action,
        action_type=action_type,  # type: ignore[arg-type]
        referenced_call_ids=observed_ids[:10],
        confidence=0.88,
        is_executable=False,
    )


class AgentLLMClient:
    """Provider abstraction for Gemini, OpenAI, Anthropic, and deterministic fallback."""

    def __init__(self, settings: Optional[Settings] = None, timeout_seconds: float = 15.0):
        self.settings = settings or get_settings()
        self.timeout_seconds = timeout_seconds

    def _build_chat_model(self) -> tuple[Optional[Any], str]:
        provider = self.settings.llm_provider.strip().lower()

        if provider == "gemini" and self.settings.gemini_api_key:
            from langchain_google_genai import ChatGoogleGenerativeAI

            model_name = self.settings.gemini_model
            return (
                ChatGoogleGenerativeAI(
                    model=model_name,
                    google_api_key=self.settings.gemini_api_key,
                    temperature=0.1,
                    timeout=self.timeout_seconds,
                ),
                model_name,
            )

        if provider == "openai" and self.settings.openai_api_key:
            from langchain_openai import ChatOpenAI

            model_name = self.settings.openai_model
            return (
                ChatOpenAI(
                    model=model_name,
                    api_key=self.settings.openai_api_key,
                    temperature=0.1,
                    timeout=self.timeout_seconds,
                    max_retries=1,
                ),
                model_name,
            )

        if provider == "anthropic" and self.settings.anthropic_api_key:
            from langchain_anthropic import ChatAnthropic

            model_name = self.settings.anthropic_model
            return (
                ChatAnthropic(
                    model=model_name,
                    api_key=self.settings.anthropic_api_key,
                    temperature=0.1,
                    timeout=self.timeout_seconds,
                    max_retries=1,
                ),
                model_name,
            )

        return None, "deterministic-rule-synthesizer"

    async def synthesize(
        self,
        system_prompt: str,
        user_prompt: str,
        context: Dict[str, Any],
    ) -> LLMCallResult:
        """
        Invoke configured LLM for structured InvestigationReport; transparently fall back
        to deterministic synthesizer if unconfigured, timed out, or failing.
        """
        t0 = time.perf_counter()
        chat_model, model_name = self._build_chat_model()

        if chat_model is None:
            report = build_deterministic_report(context)
            return LLMCallResult(
                report=report,
                mode="DETERMINISTIC_FALLBACK",
                model_name=model_name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                fallback_reason="LLM_UNCONFIGURED_OR_DETERMINISTIC",
            )

        try:
            structured_llm = chat_model.with_structured_output(InvestigationReport)
            messages = [("system", system_prompt), ("human", user_prompt)]
            report: InvestigationReport = await asyncio.wait_for(
                structured_llm.ainvoke(messages),
                timeout=self.timeout_seconds,
            )
            return LLMCallResult(
                report=report,
                mode="LLM",
                model_name=model_name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            )
        except Exception as exc:
            logger.warning(
                "LLM synthesis failed (%s); falling back to deterministic synthesizer: %s",
                model_name,
                exc,
            )
            report = build_deterministic_report(context)
            return LLMCallResult(
                report=report,
                mode="DETERMINISTIC_FALLBACK",
                model_name=f"{model_name}->fallback",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                fallback_reason=type(exc).__name__,
            )
