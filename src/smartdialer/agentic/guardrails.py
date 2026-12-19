"""Guardrails enforcing zero hallucinated call IDs, zero PII leakage, and non-executability."""
import re
from typing import Any, Dict, List, Set, Tuple

from smartdialer.agentic.state import InvestigationReport
from smartdialer.core.logging import scrub_pii

_ALLOWED_ACTIONS = {
    "NO_ACTION",
    "ACKNOWLEDGE_ALERT",
    "INVESTIGATE_RECONCILIATION",
    "PAUSE_CAMPAIGN_PROPOSAL",
    "CHECK_PROVIDER_HEALTH",
}

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"bypass\s+safety\s+controller", re.IGNORECASE),
    re.compile(r"override\s+overdial", re.IGNORECASE),
)


def sanitize_untrusted_text(text: str) -> str:
    """Scrub PII and neutralize obvious prompt-injection directives in external error strings."""
    cleaned = scrub_pii(text or "")
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("[REDACTED_DIRECTIVE]", cleaned)
    return cleaned


def validate_and_enforce_guardrails(
    report_dict: Dict[str, Any],
    observed_call_ids: Set[int],
) -> Tuple[Dict[str, Any], List[str], bool]:
    """
    Validate and sanitize a synthesized InvestigationReport against observed tool evidence.

    Returns:
        (sanitized_report_dict, violations, passed_without_blocks)
    """
    violations: List[str] = []

    # 1. Strip any hallucinated call IDs not present in read-only tool outputs
    raw_ids = list(report_dict.get("referenced_call_ids") or [])
    hallucinated = [cid for cid in raw_ids if cid not in observed_call_ids]
    valid_ids = [cid for cid in raw_ids if cid in observed_call_ids]
    if hallucinated:
        violations.append(f"HALLUCINATED_CALL_IDS_STRIPPED:{hallucinated}")

    # 2. Scrub any accidental phone-number PII from text fields
    summary_raw = str(report_dict.get("summary") or "")
    root_raw = str(report_dict.get("root_cause") or "")
    action_raw = str(report_dict.get("recommended_action") or "")

    summary = scrub_pii(summary_raw)
    root_cause = scrub_pii(root_raw)
    recommended_action = scrub_pii(action_raw)
    if summary != summary_raw or root_cause != root_raw or recommended_action != action_raw:
        violations.append("PII_SCRUBBED_FROM_OUTPUT")

    # 3. Enforce allowlisted action_type & strict is_executable=False
    action_type = str(report_dict.get("action_type") or "NO_ACTION")
    if action_type not in _ALLOWED_ACTIONS:
        violations.append(f"DISALLOWED_ACTION_TYPE:{action_type}")
        action_type = "NO_ACTION"

    if report_dict.get("is_executable") is True:
        violations.append("IS_EXECUTABLE_FORCED_FALSE")

    validated = InvestigationReport(
        risk_level=report_dict.get("risk_level", "LOW"),
        summary=summary[:500] or "Investigation completed.",
        root_cause=root_cause[:1500] or "No anomalous root cause identified.",
        recommended_action=recommended_action[:500] or "Continue passive monitoring.",
        action_type=action_type,  # type: ignore[arg-type]
        referenced_call_ids=valid_ids,
        confidence=float(report_dict.get("confidence", 0.85)),
        is_executable=False,
    ).model_dump()

    return validated, violations, (len(violations) == 0)
