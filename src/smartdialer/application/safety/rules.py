"""Deterministic safety rules evaluating authoritative state against regulatory and concurrency bounds."""
import math
from typing import Tuple, Dict, Any

from smartdialer.application.safety.models import AuthoritativeCampaignState
from smartdialer.domain.enums import SafetyDecisionType


class SafetyRuleEngine:
    """
    Evaluates campaign state against frozen safety policies.
    
    Zero Generative AI / Deterministic Only:
    All rules are boolean and numerical thresholds without probabilistic evaluation.
    """

    @staticmethod
    def evaluate_state(
        requested_calls: int,
        state: AuthoritativeCampaignState,
        is_recovered: bool = False,
    ) -> Tuple[SafetyDecisionType, int, str, str, bool]:
        """
        Evaluate authoritative state against safety invariants.
        
        Args:
            requested_calls: Number of calls proposed by the pacing engine.
            state: Live AuthoritativeCampaignState.
            is_recovered: Whether campaign has completed the 15-sample recovery sequence.
            
        Returns:
            Tuple of (decision, approved_calls, reason, reason_code, is_healthy).
        """
        # 1. Structural Telemetry Validity Check
        if not state.is_telemetry_valid:
            return (
                SafetyDecisionType.REJECT,
                0,
                "Telemetry failed structural validity or consistency checks.",
                "INVALID_TELEMETRY",
                False,
            )

        # 2. Campaign Status Invariant
        status = state.campaign_status.upper()
        if status != "ACTIVE":
            return (
                SafetyDecisionType.REJECT,
                0,
                f"Campaign is not ACTIVE (current status: '{status}'). Dialing prohibited.",
                "CAMPAIGN_NOT_ACTIVE",
                False,
            )

        # 3. Agent Availability Invariants
        if state.available_agents <= 0:
            return (
                SafetyDecisionType.REJECT,
                0,
                "Zero eligible agents available with fresh heartbeats. Dialing prohibited.",
                "ZERO_AVAILABLE_AGENTS",
                False,
            )

        # Availability Drop Check against baseline
        drop_rate = state.availability_drop_rate

        # Check: Sudden drop >= 30% -> Emergency REJECT
        if drop_rate >= 0.30:
            return (
                SafetyDecisionType.REJECT,
                0,
                f"Emergency agent drop detected ({drop_rate:.2%} >= 30.0% threshold). All dialing halted.",
                "EMERGENCY_AGENT_DROP",
                False,
            )

        # Check: Drop between 15% and < 30% -> PROGRESSIVE_FALLBACK (1:1 allocation)
        drop_fallback = (drop_rate >= 0.15)
        if drop_fallback:
            approved = min(requested_calls, state.available_agents)
            return (
                SafetyDecisionType.PROGRESSIVE_FALLBACK,
                approved,
                f"Agent availability drop ({drop_rate:.2%}) exceeds 15% predictive threshold. Fallback to progressive.",
                "AGENT_DROP_FALLBACK",
                False,
            )

        # 4. Provider Health & Circuit Breaker Invariants
        circuit = state.provider_circuit_state.upper()
        if circuit == "OPEN":
            return (
                SafetyDecisionType.REJECT,
                0,
                "Provider circuit breaker is OPEN due to carrier infrastructure failures.",
                "PROVIDER_CIRCUIT_OPEN",
                False,
            )

        if circuit == "HALF_OPEN":
            # In HALF_OPEN canary trial: suspend predictive dialing, allow at most 1 canary probe call
            approved = min(requested_calls, state.available_agents, 1)
            return (
                SafetyDecisionType.PROGRESSIVE_FALLBACK,
                approved,
                "Provider circuit is HALF_OPEN; predictive dialing suspended, single canary probe authorized.",
                "PROVIDER_CIRCUIT_HALF_OPEN",
                False,
            )

        if state.provider_error_rate > 0.15:
            approved = min(requested_calls, state.available_agents)
            return (
                SafetyDecisionType.PROGRESSIVE_FALLBACK,
                approved,
                f"Carrier error rate ({state.provider_error_rate:.1%}) exceeds 15% threshold; fallback to progressive.",
                "PROVIDER_HIGH_ERROR_RATE",
                False,
            )

        # 5. Regulatory Abandonment Rate Invariant
        if state.historical_calls_count >= 10 and state.recent_abandonment_rate > 0.03:
            approved = min(requested_calls, state.available_agents)
            return (
                SafetyDecisionType.PROGRESSIVE_FALLBACK,
                approved,
                f"Abandonment rate ({state.recent_abandonment_rate:.1%}) exceeds 3% ceiling; fallback to progressive.",
                "ABANDONMENT_RATE_BREACH",
                False,
            )

        # 6. Campaign Headroom Invariant
        # Remaining headroom = M_campaign - (Cr + Ac + Adialing + Ainitiated)
        total_active_and_in_flight = (
            state.ringing_calls
            + state.connected_agents
            + state.dialing_agents
            + state.initiated_calls
        )
        headroom = max(0, state.max_concurrent_calls - total_active_and_in_flight)
        if headroom <= 0:
            return (
                SafetyDecisionType.REJECT,
                0,
                f"Campaign concurrency quota reached ({total_active_and_in_flight}/{state.max_concurrent_calls}).",
                "HEADROOM_EXHAUSTED",
                True, # State is technically healthy, just capacity-limited
            )

        # 7. Hard Overdial Ceiling in Predictive Mode
        # In predictive mode: (Cr + C_init + Approved) <= min(M_campaign - Ac, Aa * 3.0)
        total_in_flight = state.ringing_calls + state.initiated_calls
        overdial_cap = int(math.floor(state.available_agents * 3.0))
        max_predictive_allowed = max(0, min(headroom, overdial_cap - total_in_flight))

        if requested_calls <= 0:
            return (
                SafetyDecisionType.REJECT,
                0,
                "Pacing engine proposed 0 calls.",
                "ZERO_REQUESTED_CALLS",
                True,
            )

        if requested_calls > max_predictive_allowed:
            if max_predictive_allowed > 0:
                return (
                    SafetyDecisionType.REDUCE,
                    max_predictive_allowed,
                    f"Requested {requested_calls} calls exceeds hard safety ceiling ({max_predictive_allowed}); clamped.",
                    "OVERDIAL_SAFETY_CAP",
                    True,
                )
            else:
                return (
                    SafetyDecisionType.REJECT,
                    0,
                    f"Active in-flight calls ({total_in_flight}) already saturate safe capacity.",
                    "IN_FLIGHT_SATURATION",
                    True,
                )

        # 8. All Safety Checks Cleared -> APPROVE
        return (
            SafetyDecisionType.APPROVE,
            requested_calls,
            f"All safety invariants verified. Authorized {requested_calls} predictive calls.",
            "ALL_SAFETY_CHECKS_PASSED",
            True,
        )
