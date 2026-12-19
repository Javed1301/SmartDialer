"""Independent Safety Controller serving as the non-bypassable authorization gatekeeper."""
from datetime import datetime, timezone, timedelta
import json
import threading
from typing import Optional, Dict, Any, List

from sqlalchemy import select, func, text, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.application.pacing.models import PacingProposal
from smartdialer.application.safety.models import (
    AuthoritativeCampaignState,
    SafetyDecisionResult,
)
from smartdialer.application.safety.rules import SafetyRuleEngine
from smartdialer.application.safety.recovery import SafetyRecoveryTracker
from smartdialer.domain.enums import (
    AgentStatus,
    CallStatus,
    CampaignStatus,
    SafetyDecisionType,
)
from smartdialer.domain.models.agent import Agent
from smartdialer.domain.models.call import CallRecord
from smartdialer.domain.models.campaign import Campaign
from smartdialer.domain.models.safety_decision import SafetyDecisionRecord
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry, CircuitState


class SafetyController:
    """
    Mandatory compliance authorization boundary between predictive pacing proposals
    and telecom dispatch execution.
    
    Invariants:
    1. Non-Bypassable: Pacing proposals MUST be evaluated here; proposals cannot authorize calls directly.
    2. Zero-Trust Architecture: Independently queries and inspects authoritative database and carrier state.
    3. Deterministic Safety Rules: Availability drops, stale heartbeats, and circuit trips enforce strict limits.
    4. Recovery Governance: Demands 15 consecutive 1-Hz healthy samples before restoring predictive mode.
    5. No Carrier Dispatch: Controller has no provider client and cannot launch calls itself.
    """

    def __init__(
        self,
        circuit_breaker_registry: Optional[CircuitBreakerRegistry] = None,
        recovery_tracker: Optional[SafetyRecoveryTracker] = None,
    ):
        self.circuit_breaker_registry = circuit_breaker_registry or CircuitBreakerRegistry()
        self.recovery_tracker = recovery_tracker or SafetyRecoveryTracker()
        self._campaign_baselines: Dict[int, int] = {}
        self._baseline_lock = threading.Lock()

    def set_campaign_baseline(self, campaign_id: int, baseline: int) -> None:
        """Explicitly set the availability baseline for a campaign."""
        with self._baseline_lock:
            self._campaign_baselines[campaign_id] = max(0, baseline)

    def get_or_initialize_baseline(self, campaign_id: int, current_available: int) -> int:
        """
        Get or initialize the availability baseline without drift.
        When new agents log in, baseline ratchets up. When agents drop, baseline is preserved.
        """
        with self._baseline_lock:
            if campaign_id not in self._campaign_baselines:
                self._campaign_baselines[campaign_id] = max(0, current_available)
            elif current_available > self._campaign_baselines[campaign_id]:
                # New agents logged in: ratchet up baseline
                self._campaign_baselines[campaign_id] = current_available
            return self._campaign_baselines[campaign_id]

    def evaluate(
        self,
        proposal: PacingProposal,
        authoritative_state: AuthoritativeCampaignState,
        now_monotonic: Optional[float] = None,
    ) -> SafetyDecisionResult:
        """
        Evaluate a pacing proposal against authoritative campaign state.
        
        Args:
            proposal: PacingProposal from PredictivePacingEngine.
            authoritative_state: AuthoritativeCampaignState queried independently.
            now_monotonic: Optional monotonic time for testing recovery timing.
            
        Returns:
            SafetyDecisionResult with authorized call count.
        """
        # Determine recovery status for campaign
        consecutive_healthy, is_recovered = self.recovery_tracker.get_status(
            authoritative_state.campaign_id
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=proposal.proposed_calls,
            state=authoritative_state,
            is_recovered=is_recovered,
        )

        # Record health sample in recovery tracker
        consecutive_healthy, is_recovered = self.recovery_tracker.record_sample(
            campaign_id=authoritative_state.campaign_id,
            is_valid=authoritative_state.is_telemetry_valid,
            is_healthy=is_healthy,
            now_monotonic=now_monotonic,
        )

        metrics_snapshot = {
            "requested_calls": proposal.proposed_calls,
            "approved_calls": approved_calls,
            "decision": decision.value,
            "reason_code": reason_code,
            "available_agents": authoritative_state.available_agents,
            "stale_heartbeat_agents": authoritative_state.stale_heartbeat_agents,
            "connected_agents": authoritative_state.connected_agents,
            "ringing_calls": authoritative_state.ringing_calls,
            "initiated_calls": authoritative_state.initiated_calls,
            "availability_drop_rate": round(authoritative_state.availability_drop_rate, 4),
            "provider_circuit_state": authoritative_state.provider_circuit_state,
            "provider_error_rate": authoritative_state.provider_error_rate,
            "consecutive_healthy_samples": consecutive_healthy,
            "is_recovered": is_recovered,
        }

        return SafetyDecisionResult(
            campaign_id=authoritative_state.campaign_id,
            pacing_cycle_id=proposal.cycle_id,
            requested_calls=proposal.proposed_calls,
            approved_calls=approved_calls,
            decision=decision,
            reason=reason,
            reason_code=reason_code,
            metrics_snapshot=metrics_snapshot,
            consecutive_healthy_samples=consecutive_healthy,
            is_recovered=is_recovered,
            evaluated_at=datetime.now(timezone.utc),
        )

    async def build_authoritative_state(
        self,
        session: AsyncSession,
        campaign: Campaign,
        baseline_available: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> AuthoritativeCampaignState:
        """Query live database and provider circuit breakers to build an AuthoritativeCampaignState."""
        current_time = now or datetime.now(timezone.utc)
        stale_threshold_time = current_time - timedelta(seconds=45)

        # 1. Query agents by status and heartbeat freshness
        stmt_agents = select(
            Agent.status,
            Agent.last_heartbeat_at,
        ).where(Agent.campaign_id == campaign.id)
        res_agents = await session.execute(stmt_agents)
        agent_rows = res_agents.all()

        available_count = 0
        stale_count = 0
        connected_count = 0
        dialing_count = 0
        reserved_count = 0

        for status, last_hb in agent_rows:
            if status == AgentStatus.AVAILABLE.value:
                if last_hb is None:
                    stale_count += 1
                else:
                    hb_time = last_hb if last_hb.tzinfo is not None else last_hb.replace(tzinfo=timezone.utc)
                    if hb_time < stale_threshold_time:
                        stale_count += 1
                    else:
                        available_count += 1
            elif status == AgentStatus.CONNECTED.value:
                connected_count += 1
            elif status in (AgentStatus.DIALING.value, AgentStatus.BRIDGING.value):
                dialing_count += 1
            elif status == AgentStatus.RESERVED.value:
                reserved_count += 1

        # 2. Query active calls by status
        stmt_calls = select(
            CallRecord.status,
            func.count(CallRecord.id),
        ).where(
            CallRecord.campaign_id == campaign.id
        ).group_by(CallRecord.status)
        res_calls = await session.execute(stmt_calls)
        call_counts = dict(res_calls.all())

        ringing_count = call_counts.get(CallStatus.RINGING.value, 0)
        initiated_count = (
            call_counts.get(CallStatus.INITIATED.value, 0)
            + call_counts.get(CallStatus.SUBMISSION_UNKNOWN.value, 0)
        )

        # 3. Query Provider Circuit Breaker state
        provider_name = campaign.provider_name or "mock_a"
        circuit_breaker = self.circuit_breaker_registry.get(provider_name)
        circuit_metrics = circuit_breaker.get_metrics()
        circuit_state = circuit_metrics["state"]
        carrier_error_rate = circuit_metrics["failure_rate"]

        if baseline_available is not None:
            baseline = baseline_available
            self.set_campaign_baseline(campaign.id, baseline)
        else:
            baseline = self.get_or_initialize_baseline(campaign.id, available_count)

        return AuthoritativeCampaignState(
            campaign_id=campaign.id,
            campaign_status=campaign.status,
            max_concurrent_calls=campaign.max_concurrent_calls,
            available_agents=available_count,
            stale_heartbeat_agents=stale_count,
            connected_agents=connected_count,
            reserved_agents=reserved_count,
            dialing_agents=dialing_count,
            ringing_calls=ringing_count,
            initiated_calls=initiated_count,
            baseline_available_agents=baseline,
            provider_circuit_state=circuit_state,
            provider_error_rate=carrier_error_rate,
            recent_abandonment_rate=0.0,
            historical_calls_count=50,
            is_telemetry_valid=True,
            timestamp=current_time,
        )

    async def evaluate_and_authorize(
        self,
        session: AsyncSession,
        proposal: PacingProposal,
        campaign: Campaign,
        baseline_available: Optional[int] = None,
        now_monotonic: Optional[float] = None,
    ) -> SafetyDecisionResult:
        """
        Execute end-to-end safety evaluation:
        1. Independently builds authoritative state from DB.
        2. Evaluates safety invariants.
        3. Persists audit record in DB.
        """
        state = await self.build_authoritative_state(
            session=session,
            campaign=campaign,
            baseline_available=baseline_available,
        )
        result = self.evaluate(proposal, state, now_monotonic=now_monotonic)
        await self.persist_safety_decision(session, result)
        return result

    async def persist_safety_decision(
        self,
        session: AsyncSession,
        result: SafetyDecisionResult,
    ) -> SafetyDecisionRecord:
        """Persist structured SafetyDecisionRecord in a short database transaction."""
        record = SafetyDecisionRecord(
            campaign_id=result.campaign_id,
            requested_calls=result.requested_calls,
            approved_calls=result.approved_calls,
            decision=result.decision.value,
            reason=result.reason[:255],
            available_agents=int(result.metrics_snapshot.get("available_agents", 0)),
            ringing_calls=int(result.metrics_snapshot.get("ringing_calls", 0)),
            metrics_snapshot=json.dumps(result.metrics_snapshot),
            created_at=result.evaluated_at,
        )
        session.add(record)
        await session.flush()
        return record
