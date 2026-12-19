"""Metrics collector tracking operational performance, agent utilization, and safety invariants."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Any, List, Optional, Set
import numpy as np

from smartdialer.domain.enums import (
    AgentStatus,
    CallStatus,
    ACTIVE_CALL_STATUSES,
    TERMINAL_CALL_STATUSES,
)

VALID_ACTIVE_CALL_AGENT_STATUSES = {
    AgentStatus.RESERVED.value,
    AgentStatus.DIALING.value,
    AgentStatus.BRIDGING.value,
    AgentStatus.CONNECTED.value,
    AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
}


@dataclass
class SafetyViolation:
    """Record of an invariant violation during simulation."""
    violation_type: str
    timestamp: datetime
    details: str
    is_instantaneous: bool = True
    context: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SimulationMetrics:
    """Consolidated metrics snapshot generated at simulation completion."""
    scenario_name: str
    duration_seconds: float
    simulated_duration_seconds: float
    seed: int
    
    # 1. Agent Utilization
    agent_utilization: float
    total_connected_seconds: float
    total_available_agent_seconds: float
    agent_state_seconds: Dict[str, float]
    
    # 2. Call Metrics
    calls_attempted: int
    calls_submitted: int
    calls_answered: int
    calls_connected: int
    calls_completed: int
    calls_failed: int
    calls_cancelled: int
    calls_unresolved: int
    calls_reconciled: int
    
    # 3. Pacing Metrics
    pacing_evaluations: int
    proposed_calls: int
    authorized_calls: int
    reduced_proposals: int
    rejected_proposals: int
    progressive_fallbacks: int
    actual_dispatches: int
    
    # 4. Provider Metrics
    provider_latencies_ms: List[float]
    avg_provider_latency_ms: float
    p95_provider_latency_ms: float
    provider_failures: int
    provider_timeouts: int
    circuit_breaker_trips: int
    circuit_transitions: int
    webhooks_delivered: int
    duplicate_webhooks: int
    out_of_order_webhooks: int
    
    # 5. Safety Invariant Counts (Mandatory = 0)
    overdial_violations: int
    double_reservation_violations: int
    unassigned_answer_violations: int
    premature_release_violations: int
    duplicate_active_calls_violations: int
    orphan_answered_calls: int
    
    # Violation Details
    instantaneous_violations: List[Dict[str, Any]]
    final_violations: List[Dict[str, Any]]

    def is_safe(self) -> bool:
        """True if and only if ALL mandatory safety invariants are 100% satisfied."""
        return (
            self.overdial_violations == 0
            and self.double_reservation_violations == 0
            and self.unassigned_answer_violations == 0
            and self.premature_release_violations == 0
            and self.duplicate_active_calls_violations == 0
            and self.orphan_answered_calls == 0
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert metrics to serializable dictionary."""
        return {
            "scenario_name": self.scenario_name,
            "duration_seconds": self.duration_seconds,
            "simulated_duration_seconds": self.simulated_duration_seconds,
            "seed": self.seed,
            "is_safe": self.is_safe(),
            "agent_utilization": round(self.agent_utilization, 4),
            "utilization_breakdown": {
                "total_connected_seconds": round(self.total_connected_seconds, 2),
                "total_available_agent_seconds": round(self.total_available_agent_seconds, 2),
                "state_seconds": {k: round(v, 2) for k, v in self.agent_state_seconds.items()},
            },
            "call_metrics": {
                "attempted": self.calls_attempted,
                "submitted": self.calls_submitted,
                "answered": self.calls_answered,
                "connected": self.calls_connected,
                "completed": self.calls_completed,
                "failed": self.calls_failed,
                "cancelled": self.calls_cancelled,
                "unresolved": self.calls_unresolved,
                "reconciled": self.calls_reconciled,
            },
            "pacing_metrics": {
                "evaluations": self.pacing_evaluations,
                "proposed_calls": self.proposed_calls,
                "authorized_calls": self.authorized_calls,
                "reduced_proposals": self.reduced_proposals,
                "rejected_proposals": self.rejected_proposals,
                "progressive_fallbacks": self.progressive_fallbacks,
                "actual_dispatches": self.actual_dispatches,
            },
            "provider_metrics": {
                "avg_latency_ms": round(self.avg_provider_latency_ms, 2),
                "p95_latency_ms": round(self.p95_provider_latency_ms, 2),
                "failures": self.provider_failures,
                "timeouts": self.provider_timeouts,
                "circuit_trips": self.circuit_breaker_trips,
                "circuit_transitions": self.circuit_transitions,
                "webhooks_delivered": self.webhooks_delivered,
                "duplicate_webhooks": self.duplicate_webhooks,
                "out_of_order_webhooks": self.out_of_order_webhooks,
            },
            "safety_invariants": {
                "overdial_violations": self.overdial_violations,
                "double_reservations": self.double_reservation_violations,
                "unassigned_answers": self.unassigned_answer_violations,
                "premature_releases": self.premature_release_violations,
                "duplicate_active_calls": self.duplicate_active_calls_violations,
                "orphan_answered_calls": self.orphan_answered_calls,
            },
            "violations_detail": {
                "instantaneous_count": len(self.instantaneous_violations),
                "final_count": len(self.final_violations),
                "instantaneous": self.instantaneous_violations[:20],
                "final": self.final_violations[:20],
            },
        }


class SimulationMetricsCollector:
    """
    Live collector recording telemetry and verifying safety invariants on every discrete event.
    """

    def __init__(self, scenario_name: str, seed: int = 42):
        self.scenario_name = scenario_name
        self.seed = seed

        # Agent state tracking for continuous utilization
        # Map agent_id -> (last_status, last_transition_timestamp)
        self._agent_state: Dict[int, str] = {}
        self._agent_last_transition_time: Dict[int, datetime] = {}
        self._agent_state_accumulators: Dict[str, float] = {
            s.value: 0.0 for s in AgentStatus
        }

        # Call tracking
        self.calls_attempted = 0
        self.calls_submitted = 0
        self.calls_answered = 0
        self.calls_connected = 0
        self.calls_completed = 0
        self.calls_failed = 0
        self.calls_cancelled = 0
        self.calls_reconciled = 0

        # Pacing tracking
        self.pacing_evaluations = 0
        self.proposed_calls = 0
        self.authorized_calls = 0
        self.reduced_proposals = 0
        self.rejected_proposals = 0
        self.progressive_fallbacks = 0
        self.actual_dispatches = 0

        # Provider tracking
        self.provider_latencies_ms: List[float] = []
        self.provider_failures = 0
        self.provider_timeouts = 0
        self.circuit_breaker_trips = 0
        self.circuit_transitions = 0
        self.webhooks_delivered = 0
        self.duplicate_webhooks = 0
        self.out_of_order_webhooks = 0

        # Violations lists
        self.instantaneous_violations: List[SafetyViolation] = []
        self.final_violations: List[SafetyViolation] = []

        # Tracking active call assignments: agent_id -> set of active call_ids
        self._agent_active_calls: Dict[int, Set[int]] = {}

    def register_agent(self, agent_id: int, initial_status: AgentStatus, now: datetime) -> None:
        """Register an agent's initial status at simulation start."""
        self._agent_state[agent_id] = initial_status.value
        self._agent_last_transition_time[agent_id] = now
        self._agent_active_calls[agent_id] = set()

    def record_agent_transition(
        self,
        agent_id: int,
        new_status: AgentStatus,
        now: datetime,
    ) -> None:
        """Record an agent state change and accumulate duration in previous state."""
        prev_status = self._agent_state.get(agent_id, AgentStatus.OFFLINE.value)
        prev_time = self._agent_last_transition_time.get(agent_id, now)

        delta = (now - prev_time).total_seconds()
        if delta > 0:
            self._agent_state_accumulators[prev_status] = (
                self._agent_state_accumulators.get(prev_status, 0.0) + delta
            )

        self._agent_state[agent_id] = new_status.value
        self._agent_last_transition_time[agent_id] = now

    def flush_agent_times(self, now: datetime) -> None:
        """Flush remaining elapsed time for all agents up to simulation end."""
        for agent_id, prev_status in self._agent_state.items():
            prev_time = self._agent_last_transition_time.get(agent_id, now)
            delta = (now - prev_time).total_seconds()
            if delta > 0:
                self._agent_state_accumulators[prev_status] = (
                    self._agent_state_accumulators.get(prev_status, 0.0) + delta
                )
            self._agent_last_transition_time[agent_id] = now

    def record_pacing_evaluation(
        self,
        proposed: int,
        authorized: int,
        is_reduced: bool,
        is_rejected: bool,
        is_fallback: bool,
    ) -> None:
        """Record one cycle of predictive pacing evaluation."""
        self.pacing_evaluations += 1
        self.proposed_calls += proposed
        self.authorized_calls += authorized
        if is_reduced:
            self.reduced_proposals += 1
        if is_rejected:
            self.rejected_proposals += 1
        if is_fallback:
            self.progressive_fallbacks += 1

    def record_dispatch(self, count: int = 1) -> None:
        self.actual_dispatches += count

    def record_provider_result(self, outcome: str, latency_ms: float) -> None:
        self.provider_latencies_ms.append(latency_ms)
        if outcome in ("REJECTED", "CARRIER_REJECTED"):
            self.provider_failures += 1
        elif outcome in ("TIMEOUT", "DISPATCHER_TIMEOUT"):
            self.provider_timeouts += 1

    def record_webhook(self, is_duplicate: bool = False, is_out_of_order: bool = False) -> None:
        self.webhooks_delivered += 1
        if is_duplicate:
            self.duplicate_webhooks += 1
        if is_out_of_order:
            self.out_of_order_webhooks += 1

    def record_circuit_trip(self) -> None:
        self.circuit_breaker_trips += 1
        self.circuit_transitions += 1

    def record_circuit_transition(self) -> None:
        self.circuit_transitions += 1

    # --- Safety Invariant Verifications ---

    def verify_instantaneous_allocation(
        self,
        agent_id: Optional[int],
        call_id: int,
        now: datetime,
    ) -> None:
        """Verify that an agent reservation does not cause double reservations."""
        if agent_id is None:
            return

        active = self._agent_active_calls.setdefault(agent_id, set())
        if len(active) > 0 and call_id not in active:
            # DOUBLE RESERVATION VIOLATION!
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="DOUBLE_RESERVATION",
                    timestamp=now,
                    details=f"Agent {agent_id} already owns active calls {active}; attempted to add call {call_id}",
                    context={"agent_id": agent_id, "call_id": call_id, "active_calls": list(active)},
                )
            )
        active.add(call_id)

    def record_call_terminal(self, agent_id: Optional[int], call_id: int) -> None:
        """Release call from active agent assignments upon reaching terminal state."""
        if agent_id and agent_id in self._agent_active_calls:
            self._agent_active_calls[agent_id].discard(call_id)

    def verify_answered_call_ownership(
        self,
        call_id: int,
        agent_id: Optional[int],
        agent_status: Optional[str],
        now: datetime,
    ) -> None:
        """Verify that an answered or connected call has valid authoritative agent ownership.

        Valid active states: RESERVED, DIALING, BRIDGING, CONNECTED, AGENT_OCCUPANCY_UNKNOWN.
        OFFLINE, PAUSED, AVAILABLE, WRAP_UP, or None indicate no valid ownership.
        """
        if agent_id is None or agent_status not in VALID_ACTIVE_CALL_AGENT_STATUSES:
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="UNASSIGNED_ANSWER",
                    timestamp=now,
                    details=f"Call {call_id} answered without active valid agent ownership (agent_id={agent_id}, status={agent_status})",
                    context={"call_id": call_id, "agent_id": agent_id, "agent_status": agent_status},
                )
            )

    def verify_no_overdial(
        self,
        active_calls_count: int,
        total_agent_capacity: int,
        now: datetime,
    ) -> None:
        """Verify that active agent-bound calls (evaluating ACTIVE_CALL_STATUSES) never exceed total agent capacity."""
        if active_calls_count > total_agent_capacity:
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="OVERDIAL_VIOLATION",
                    timestamp=now,
                    details=f"Active calls ({active_calls_count}) exceeds total agent capacity ({total_agent_capacity})",
                    context={"active_calls": active_calls_count, "capacity": total_agent_capacity},
                )
            )

    def verify_dispatch_authorization(
        self,
        dispatched_count: int,
        authorized_count: int,
        now: datetime,
    ) -> None:
        """Verify that actual call dispatches never exceed authorized calls from SafetyController."""
        if dispatched_count > authorized_count:
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="OVERDIAL_VIOLATION",
                    timestamp=now,
                    details=f"Dispatched calls ({dispatched_count}) exceeds authorized quota ({authorized_count})",
                    context={"dispatched": dispatched_count, "authorized": authorized_count},
                )
            )

    def verify_orphan_answered_call(
        self,
        call_id: Optional[int],
        call_exists: bool,
        agent_id: Optional[int],
        agent_exists: bool,
        agent_current_call_id: Optional[int],
        agent_status: Optional[str],
        now: datetime,
    ) -> bool:
        """
        Verify that an answered call is not orphaned:
        1. Call record must exist.
        2. Must have a valid agent assignment (agent_id is not None and > 0).
        3. Assigned agent must exist.
        4. Assigned agent's current_call_id must match call_id.
        5. Assigned agent must be in a valid active lifecycle state:
           {RESERVED, DIALING, BRIDGING, CONNECTED, AGENT_OCCUPANCY_UNKNOWN}.
           AVAILABLE, PAUSED, OFFLINE, and WRAP_UP are NOT valid active ownership states.
        
        Returns True if valid, False if orphaned (recording ORPHAN_ANSWERED_CALL violation).
        """
        reason = None
        if not call_exists or call_id is None or call_id <= 0:
            reason = f"Answered call {call_id} has no valid call record."
        elif agent_id is None or agent_id <= 0:
            reason = f"Answered call {call_id} has no valid agent assignment (agent_id={agent_id})."
        elif not agent_exists:
            reason = f"Answered call {call_id} references non-existent agent {agent_id}."
        elif agent_current_call_id != call_id:
            reason = f"Answered call {call_id} references agent {agent_id} whose current_call_id ({agent_current_call_id}) does not match."
        elif agent_status not in VALID_ACTIVE_CALL_AGENT_STATUSES:
            reason = f"Answered call {call_id} references agent {agent_id} in invalid state '{agent_status}' (must be in {sorted(list(VALID_ACTIVE_CALL_AGENT_STATUSES))})."

        if reason:
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="ORPHAN_ANSWERED_CALL",
                    timestamp=now,
                    details=reason,
                    context={
                        "call_id": call_id,
                        "agent_id": agent_id,
                        "agent_current_call_id": agent_current_call_id,
                        "agent_status": agent_status,
                    },
                )
            )
            return False
        return True

    def verify_unassigned_active_call(
        self,
        call_id: int,
        status: str,
        now: datetime,
    ) -> None:
        """Verify that an active call is not unassigned (agent_id IS NULL)."""
        self.instantaneous_violations.append(
            SafetyViolation(
                violation_type="UNASSIGNED_CALL",
                timestamp=now,
                details=f"Active call {call_id} in status '{status}' has no assigned agent (agent_id IS NULL).",
                context={"call_id": call_id, "status": status},
            )
        )

    def verify_no_duplicate_active_calls(
        self,
        agent_id: int,
        active_call_ids: List[int],
        now: datetime,
    ) -> None:
        """Verify that an agent never owns multiple active calls simultaneously."""
        if len(active_call_ids) > 1:
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="DUPLICATE_ACTIVE_CALL",
                    timestamp=now,
                    details=f"Agent {agent_id} owns multiple active calls simultaneously: {active_call_ids}",
                    context={"agent_id": agent_id, "active_call_ids": active_call_ids},
                )
            )

    def verify_premature_release(
        self,
        agent_id: int,
        call_id: int,
        call_status: str,
        now: datetime,
    ) -> None:
        """Verify that an agent was not released to AVAILABLE while call is active."""
        if call_status not in (CallStatus.COMPLETED.value, CallStatus.FAILED.value, CallStatus.CANCELLED.value):
            self.instantaneous_violations.append(
                SafetyViolation(
                    violation_type="PREMATURE_RELEASE",
                    timestamp=now,
                    details=f"Agent {agent_id} released to AVAILABLE while call {call_id} is still active in status {call_status}",
                    context={"agent_id": agent_id, "call_id": call_id, "call_status": call_status},
                )
            )

    def record_final_violation(self, violation_type: str, details: str, context: Dict[str, Any], timestamp: datetime) -> None:
        """Record a final-state invariant violation."""
        self.final_violations.append(
            SafetyViolation(
                violation_type=violation_type,
                timestamp=timestamp,
                details=details,
                is_instantaneous=False,
                context=context,
            )
        )

    def build_summary(
        self,
        duration_seconds: float,
        simulated_duration_seconds: float,
        now: datetime,
        unresolved_calls_count: int = 0,
        orphan_answered_count: int = 0,
    ) -> SimulationMetrics:
        """Compile final comprehensive metrics object."""
        self.flush_agent_times(now)

        # Agent Utilization:
        # Numerator: Total time spent in CONNECTED
        connected_seconds = self._agent_state_accumulators.get(AgentStatus.CONNECTED.value, 0.0)

        # Denominator: Total AVAILABLE agent time:
        # Sum of: AVAILABLE, RESERVED, DIALING, BRIDGING, CONNECTED, WRAP_UP.
        # Excludes: OFFLINE, PAUSED, AGENT_OCCUPANCY_UNKNOWN.
        available_states = {
            AgentStatus.AVAILABLE.value,
            AgentStatus.RESERVED.value,
            AgentStatus.DIALING.value,
            AgentStatus.BRIDGING.value,
            AgentStatus.CONNECTED.value,
            AgentStatus.WRAP_UP.value,
        }
        total_available_seconds = sum(
            self._agent_state_accumulators.get(s, 0.0) for s in available_states
        )
        utilization = (connected_seconds / total_available_seconds) if total_available_seconds > 0 else 0.0

        # Latency percentiles
        if self.provider_latencies_ms:
            avg_lat = float(np.mean(self.provider_latencies_ms))
            p95_lat = float(np.percentile(self.provider_latencies_ms, 95))
        else:
            avg_lat = 0.0
            p95_lat = 0.0

        # Tally violation types
        overdials = sum(1 for v in self.instantaneous_violations if v.violation_type == "OVERDIAL_VIOLATION")
        double_res = sum(1 for v in self.instantaneous_violations if v.violation_type == "DOUBLE_RESERVATION")
        unassigned = sum(1 for v in self.instantaneous_violations if v.violation_type == "UNASSIGNED_ANSWER")
        premature = sum(1 for v in self.instantaneous_violations if v.violation_type == "PREMATURE_RELEASE")
        dup_active = sum(1 for v in self.instantaneous_violations if v.violation_type == "DUPLICATE_ACTIVE_CALL")
        orphan_inst = sum(1 for v in self.instantaneous_violations if v.violation_type in ("ORPHAN_ANSWERED_CALL", "ORPHAN_ANSWERED_CALLS", "UNASSIGNED_CALL"))
        total_orphans = orphan_inst + orphan_answered_count

        return SimulationMetrics(
            scenario_name=self.scenario_name,
            duration_seconds=duration_seconds,
            simulated_duration_seconds=simulated_duration_seconds,
            seed=self.seed,
            agent_utilization=utilization,
            total_connected_seconds=connected_seconds,
            total_available_agent_seconds=total_available_seconds,
            agent_state_seconds=dict(self._agent_state_accumulators),
            calls_attempted=self.calls_attempted,
            calls_submitted=self.calls_submitted,
            calls_answered=self.calls_answered,
            calls_connected=self.calls_connected,
            calls_completed=self.calls_completed,
            calls_failed=self.calls_failed,
            calls_cancelled=self.calls_cancelled,
            calls_unresolved=unresolved_calls_count,
            calls_reconciled=self.calls_reconciled,
            pacing_evaluations=self.pacing_evaluations,
            proposed_calls=self.proposed_calls,
            authorized_calls=self.authorized_calls,
            reduced_proposals=self.reduced_proposals,
            rejected_proposals=self.rejected_proposals,
            progressive_fallbacks=self.progressive_fallbacks,
            actual_dispatches=self.actual_dispatches,
            provider_latencies_ms=self.provider_latencies_ms,
            avg_provider_latency_ms=avg_lat,
            p95_provider_latency_ms=p95_lat,
            provider_failures=self.provider_failures,
            provider_timeouts=self.provider_timeouts,
            circuit_breaker_trips=self.circuit_breaker_trips,
            circuit_transitions=self.circuit_transitions,
            webhooks_delivered=self.webhooks_delivered,
            duplicate_webhooks=self.duplicate_webhooks,
            out_of_order_webhooks=self.out_of_order_webhooks,
            overdial_violations=overdials,
            double_reservation_violations=double_res,
            unassigned_answer_violations=unassigned,
            premature_release_violations=premature,
            duplicate_active_calls_violations=dup_active,
            orphan_answered_calls=total_orphans,
            instantaneous_violations=[
                {"type": v.violation_type, "timestamp": v.timestamp.isoformat(), "details": v.details}
                for v in self.instantaneous_violations
            ],
            final_violations=[
                {"type": v.violation_type, "timestamp": v.timestamp.isoformat(), "details": v.details}
                for v in self.final_violations
            ],
        )
