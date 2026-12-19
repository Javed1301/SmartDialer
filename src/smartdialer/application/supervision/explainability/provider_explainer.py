"""Deterministic explainability generator for telecom provider reliability telemetry."""
from typing import Any, Dict

from smartdialer.application.supervision.telemetry import ProviderStatsSnapshot


class ProviderExplainer:
    """
    Deterministic explainability engine summarizing telecom provider telemetry.
    Translates raw carrier latency, error rates, and circuit transitions into transparent health assessments.
    """

    @classmethod
    def explain_provider_health(cls, stats: ProviderStatsSnapshot) -> Dict[str, Any]:
        """Produce a human-readable explanation of a telecom provider's operational health."""
        issues = []
        is_healthy = True

        if stats.circuit_state == "OPEN":
            issues.append(f"Circuit breaker is OPEN ({stats.consecutive_failures} consecutive failures).")
            is_healthy = False
        elif stats.circuit_state == "HALF_OPEN":
            issues.append("Circuit breaker is in HALF_OPEN recovery test mode.")
            is_healthy = False

        if stats.latency_ms > 400.0:
            issues.append(f"Round-trip submission latency is elevated at {stats.latency_ms:.1f}ms (threshold 400ms).")
            is_healthy = False

        if stats.error_rate > 0.10:
            issues.append(f"Submission error rate is high at {stats.error_rate * 100:.1f}% (threshold 10%).")
            is_healthy = False

        if stats.timeout_count > 0:
            issues.append(f"Provider experienced {stats.timeout_count} request timeout(s).")

        if is_healthy and not issues:
            narrative = (
                f"Provider '{stats.provider_name}' is fully healthy. "
                f"Circuit is CLOSED, latency is nominal ({stats.latency_ms:.1f}ms), "
                f"error rate is {stats.error_rate * 100:.1f}%."
            )
        else:
            narrative = f"Provider '{stats.provider_name}' health is degraded: " + " ".join(issues)

        return {
            "provider_name": stats.provider_name,
            "is_healthy": is_healthy,
            "circuit_state": stats.circuit_state,
            "latency_ms": stats.latency_ms,
            "error_rate": stats.error_rate,
            "consecutive_failures": stats.consecutive_failures,
            "timeout_count": stats.timeout_count,
            "open_transitions_count": stats.open_transitions_count,
            "narrative": narrative,
            "identified_issues": issues,
        }
