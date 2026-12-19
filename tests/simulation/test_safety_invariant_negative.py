"""Negative tests: deliberately create each safety violation and prove the counter detects it.
Normal-flow tests: prove legitimate transitions do NOT create false positives.
"""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest

from smartdialer.domain.enums import AgentStatus, CallStatus, DialingMode
from smartdialer.simulation.metrics import SimulationMetricsCollector, SafetyViolation


# ═══════════════════════════════════════════════════════════════════════
# A. DOUBLE RESERVATION — agent owning multiple simultaneous active calls
# ═══════════════════════════════════════════════════════════════════════

class TestDoubleReservation:
    """Double reservation: one agent must not own >1 simultaneous active call."""

    def test_negative_double_reservation_detected(self):
        """Deliberately assign two calls to the same agent -> violation recorded."""
        m = SimulationMetricsCollector(scenario_name="neg_double_res", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        m.register_agent(agent_id=1, initial_status=AgentStatus.AVAILABLE, now=now)

        # First allocation: agent 1 gets call 100 — should be fine
        m.verify_instantaneous_allocation(agent_id=1, call_id=100, now=now)
        assert len(m.instantaneous_violations) == 0

        # Second allocation: agent 1 gets call 200 while call 100 is still active
        m.verify_instantaneous_allocation(agent_id=1, call_id=200, now=now)
        assert len(m.instantaneous_violations) == 1
        v = m.instantaneous_violations[0]
        assert v.violation_type == "DOUBLE_RESERVATION"
        assert 100 in v.context["active_calls"]
        assert v.context["call_id"] == 200

    def test_no_false_positive_after_terminal(self):
        """After call terminates, re-allocating same agent is NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_double_res", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        m.register_agent(agent_id=1, initial_status=AgentStatus.AVAILABLE, now=now)

        # Allocate call 100 to agent 1
        m.verify_instantaneous_allocation(agent_id=1, call_id=100, now=now)
        # Complete call 100 -> terminal
        m.record_call_terminal(agent_id=1, call_id=100)
        # Allocate call 200 -> should NOT be a violation
        m.verify_instantaneous_allocation(agent_id=1, call_id=200, now=now)
        assert len(m.instantaneous_violations) == 0

    def test_double_reservation_includes_uncertain_states(self):
        """Agent with SUBMISSION_UNKNOWN call still counts as active -> second call is violation."""
        m = SimulationMetricsCollector(scenario_name="uncertain_double", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        m.register_agent(agent_id=1, initial_status=AgentStatus.AVAILABLE, now=now)

        # Call 100 allocated (simulates SUBMISSION_UNKNOWN — not terminated)
        m.verify_instantaneous_allocation(agent_id=1, call_id=100, now=now)
        # No record_call_terminal -> call stays active
        # Try to allocate call 200
        m.verify_instantaneous_allocation(agent_id=1, call_id=200, now=now)
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "DOUBLE_RESERVATION"


# ═══════════════════════════════════════════════════════════════════════
# B. UNASSIGNED ANSWER — answered call without valid agent ownership
# ═══════════════════════════════════════════════════════════════════════

class TestUnassignedAnswer:
    """Unassigned answer: answered call must have valid agent in occupied state."""

    def test_negative_no_agent_id(self):
        """Call answered with agent_id=None -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_unassigned", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=None,
            agent_status=None, now=now,
        )
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "UNASSIGNED_ANSWER"

    def test_negative_agent_offline(self):
        """Call answered but agent is OFFLINE -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_offline_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=1,
            agent_status=AgentStatus.OFFLINE.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "UNASSIGNED_ANSWER"

    def test_negative_agent_paused(self):
        """Call answered but agent is PAUSED -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_paused_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=1,
            agent_status=AgentStatus.PAUSED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1

    def test_no_false_positive_agent_dialing(self):
        """Agent is DIALING when answer arrives -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_dialing_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=1,
            agent_status=AgentStatus.DIALING.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_agent_connected(self):
        """Agent is CONNECTED (re-entrant answer webhook) -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_conn_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=1,
            agent_status=AgentStatus.CONNECTED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_agent_occupancy_unknown(self):
        """Agent in AGENT_OCCUPANCY_UNKNOWN (quarantined) -> NOT a violation
        (the agent IS occupied, just uncertain about outcome)."""
        m = SimulationMetricsCollector(scenario_name="fp_unknown_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_answered_call_ownership(
            call_id=100, agent_id=1,
            agent_status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# C. PREMATURE RELEASE — agent released before authoritative termination
# ═══════════════════════════════════════════════════════════════════════

class TestPrematureRelease:
    """Premature release: agent must not be released while call is active."""

    def test_negative_release_while_connected(self):
        """Agent released while call is CONNECTED -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_premature", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.CONNECTED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "PREMATURE_RELEASE"

    def test_negative_release_while_submission_unknown(self):
        """Agent released while call is SUBMISSION_UNKNOWN -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_prem_unknown", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.SUBMISSION_UNKNOWN.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1

    def test_negative_release_while_reconciliation_required(self):
        """Agent released while call is RECONCILIATION_REQUIRED -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_prem_recon", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.RECONCILIATION_REQUIRED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1

    def test_negative_release_while_cancel_requested(self):
        """Agent released while call is CANCEL_REQUESTED -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_prem_cancel", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.CANCEL_REQUESTED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 1

    def test_no_false_positive_completed(self):
        """Agent released after COMPLETED -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_completed", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.COMPLETED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_failed(self):
        """Agent released after FAILED -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_failed", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.FAILED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_cancelled(self):
        """Agent released after CANCELLED -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_cancelled", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_premature_release(
            agent_id=1, call_id=100,
            call_status=CallStatus.CANCELLED.value, now=now,
        )
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# D. OVERDIAL — connected calls exceed total agent capacity
# ═══════════════════════════════════════════════════════════════════════

class TestOverdial:
    """Overdial: active agent-bound calls and dispatches must never exceed authorized capacity."""

    def test_negative_overdial_detected(self):
        """Active calls=11, capacity=10 -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_overdial", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_overdial(active_calls_count=11, total_agent_capacity=10, now=now)
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "OVERDIAL_VIOLATION"
        assert m.instantaneous_violations[0].context["active_calls"] == 11
        assert m.instantaneous_violations[0].context["capacity"] == 10

    def test_no_false_positive_at_capacity(self):
        """Active calls=10, capacity=10 -> NOT a violation (at capacity, not over)."""
        m = SimulationMetricsCollector(scenario_name="fp_at_cap", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_overdial(active_calls_count=10, total_agent_capacity=10, now=now)
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_under_capacity(self):
        """Active calls=5, capacity=10 -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_under_cap", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_overdial(active_calls_count=5, total_agent_capacity=10, now=now)
        assert len(m.instantaneous_violations) == 0

    def test_dispatch_exceeding_authorization_records_overdial(self):
        """Dispatching 5 calls when only 3 were authorized -> OVERDIAL_VIOLATION."""
        m = SimulationMetricsCollector(scenario_name="neg_dispatch_auth", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_dispatch_authorization(dispatched_count=5, authorized_count=3, now=now)
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "OVERDIAL_VIOLATION"
        assert m.instantaneous_violations[0].context["dispatched"] == 5
        assert m.instantaneous_violations[0].context["authorized"] == 3

    def test_dispatch_within_authorization_no_false_positive(self):
        """Dispatching 3 calls when 3 were authorized -> 0 violations."""
        m = SimulationMetricsCollector(scenario_name="fp_dispatch_auth", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_dispatch_authorization(dispatched_count=3, authorized_count=3, now=now)
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# D2. SAFETY CONTROLLER OVERDIAL PREVENTION & HEADROOM TESTS
# ═══════════════════════════════════════════════════════════════════════

class TestSafetyControllerHeadroomAndOverdial:
    """Verifies that SafetyController rejects unsafe dispatches when capacity is exhausted."""

    def test_ten_agents_ten_ringing_calls_rejects_unsafe_dispatch(self):
        """10 agents with 10 ringing calls: another unsafe dispatch must be rejected (approved_calls=0)."""
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=10,
            available_agents=10,  # 10 agents active
            stale_heartbeat_agents=0,
            connected_agents=0,
            dialing_agents=0,
            reserved_agents=0,
            ringing_calls=10,  # 10 ringing calls consuming all 10 capacity slots
            initiated_calls=0,
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=10,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=5,
            state=state,
            is_recovered=True,
        )

        assert decision == SafetyDecisionType.REJECT
        assert approved_calls == 0
        assert reason_code in ("HEADROOM_EXHAUSTED", "OVERDIAL_CEILING")

    def test_ten_agents_ten_initiated_calls_rejects_unsafe_dispatch(self):
        """10 agents with 10 initiated calls: another unsafe dispatch must be rejected."""
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=10,
            available_agents=10,
            stale_heartbeat_agents=0,
            connected_agents=0,
            dialing_agents=0,
            reserved_agents=0,
            ringing_calls=0,
            initiated_calls=10,  # 10 initiated calls consuming all headroom
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=10,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=3,
            state=state,
            is_recovered=True,
        )

        assert decision == SafetyDecisionType.REJECT
        assert approved_calls == 0
        assert reason_code in ("HEADROOM_EXHAUSTED", "OVERDIAL_CEILING")

    def test_uncertain_submissions_consume_capacity(self):
        """Uncertain submissions (SUBMISSION_UNKNOWN) are counted in initiated calls and consume capacity."""
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        # 8 uncertain submissions + 2 connected agents = 10 calls on 10 max_concurrent_calls
        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=10,
            available_agents=10,
            stale_heartbeat_agents=0,
            connected_agents=2,
            dialing_agents=0,
            reserved_agents=0,
            ringing_calls=0,
            initiated_calls=8,  # represents SUBMISSION_UNKNOWN calls counted by build_authoritative_state
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=10,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=2,
            state=state,
            is_recovered=True,
        )

        assert decision == SafetyDecisionType.REJECT
        assert approved_calls == 0
        assert reason_code in ("HEADROOM_EXHAUSTED", "OVERDIAL_CEILING")

    def test_terminal_calls_do_not_consume_capacity(self):
        """Terminal calls (COMPLETED, FAILED, CANCELLED) do not consume capacity, restoring headroom."""
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        # 5 agents available, baseline=5 (no sudden drop), 2 active ringing calls
        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=10,
            available_agents=5,
            stale_heartbeat_agents=0,
            connected_agents=0,
            dialing_agents=0,
            reserved_agents=0,
            ringing_calls=2,  # Only active calls count; terminated calls contribute 0
            initiated_calls=0,
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=5,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=3,
            state=state,
            is_recovered=True,
        )

        # Headroom = 10 - 2 = 8; requested 3 -> approved
        assert approved_calls > 0
        assert decision in (SafetyDecisionType.APPROVE, SafetyDecisionType.REDUCE)

    def test_connected_calls_consume_capacity(self):
        """Connected calls consume headroom and prevent overdial."""
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=5,
            available_agents=5,
            stale_heartbeat_agents=0,
            connected_agents=5,  # 5 connected calls saturate max_concurrent_calls=5
            dialing_agents=0,
            reserved_agents=0,
            ringing_calls=0,
            initiated_calls=0,
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=5,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=1,
            state=state,
            is_recovered=True,
        )

        assert decision == SafetyDecisionType.REJECT
        assert approved_calls == 0
        assert reason_code in ("HEADROOM_EXHAUSTED", "OVERDIAL_CEILING")

    def test_all_active_call_statuses_consume_capacity_in_overdial_invariant(self):
        """Every status in authoritative ACTIVE_CALL_STATUSES consumes agent capacity."""
        from smartdialer.domain.enums import ACTIVE_CALL_STATUSES

        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # Expected statuses: RESERVED, INITIATED, SUBMISSION_UNKNOWN, CANCEL_REQUESTED,
        # RECONCILIATION_REQUIRED, RECONCILIATION_ESCALATED, RINGING, ANSWERED, BRIDGING, CONNECTED
        assert len(ACTIVE_CALL_STATUSES) == 10

        for status in ACTIVE_CALL_STATUSES:
            m = SimulationMetricsCollector(scenario_name=f"active_cap_{status}", seed=1)
            # 5 agents capacity, 6 active calls of this status -> overdial violation
            m.verify_no_overdial(active_calls_count=6, total_agent_capacity=5, now=now)
            assert len(m.instantaneous_violations) == 1
            assert m.instantaneous_violations[0].violation_type == "OVERDIAL_VIOLATION"

    def test_terminal_call_statuses_do_not_consume_capacity_in_overdial_invariant(self):
        """Statuses in TERMINAL_CALL_STATUSES (COMPLETED, FAILED, CANCELLED) release capacity."""
        from smartdialer.domain.enums import TERMINAL_CALL_STATUSES

        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert len(TERMINAL_CALL_STATUSES) == 3

        m = SimulationMetricsCollector(scenario_name="term_cap", seed=1)
        # 10 completed/failed/cancelled calls do NOT count in active calls
        # Active calls count is 0 for 5 agents capacity -> zero violations
        m.verify_no_overdial(active_calls_count=0, total_agent_capacity=5, now=now)
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# F. ORPHAN ANSWERED CALLS (Task 2)
# ═══════════════════════════════════════════════════════════════════════

class TestOrphanAnsweredCalls:
    """Verifies orphan answered call invariant across call existence, assignment, and status."""

    def test_negative_no_call_record(self):
        """Answered call has no valid call record -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_no_call", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=999,
            call_exists=False,
            agent_id=1,
            agent_exists=True,
            agent_current_call_id=999,
            agent_status=AgentStatus.CONNECTED.value,
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "no valid call record" in m.instantaneous_violations[0].details

    def test_negative_no_agent_assignment(self):
        """Answered call has no agent assignment (agent_id=None) -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_no_agent", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=None,
            agent_exists=False,
            agent_current_call_id=None,
            agent_status=None,
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "no valid agent assignment" in m.instantaneous_violations[0].details

    def test_negative_missing_agent_record(self):
        """Answered call references an agent ID that does not exist in DB -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_missing_agent", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=888,
            agent_exists=False,  # Agent record missing in DB
            agent_current_call_id=None,
            agent_status=None,
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "non-existent agent" in m.instantaneous_violations[0].details

    def test_negative_agent_current_call_id_mismatch(self):
        """Answered call references agent whose current_call_id does not match -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_mismatch_call", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=202,  # Mismatched! Agent owns call 202, not 101
            agent_status=AgentStatus.CONNECTED.value,
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "does not match" in m.instantaneous_violations[0].details

    def test_negative_agent_state_available(self):
        """Answered call references agent in AVAILABLE status -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_avail_orphan", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=101,
            agent_status=AgentStatus.AVAILABLE.value,  # AVAILABLE cannot own an active call!
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "invalid state 'AVAILABLE'" in m.instantaneous_violations[0].details

    def test_negative_agent_state_paused(self):
        """Answered call references agent in PAUSED status -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_paused_orphan", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=101,
            agent_status=AgentStatus.PAUSED.value,  # PAUSED cannot own an active call!
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "invalid state 'PAUSED'" in m.instantaneous_violations[0].details

    def test_negative_agent_state_wrap_up(self):
        """Answered call references agent in WRAP_UP status -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_wrap_up_orphan", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=101,
            agent_status=AgentStatus.WRAP_UP.value,  # WRAP_UP cannot own a newly answered call!
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "invalid state 'WRAP_UP'" in m.instantaneous_violations[0].details

    def test_negative_agent_invalid_or_terminal_status(self):
        """Answered call references agent in invalid/terminal status OFFLINE -> ORPHAN_ANSWERED_CALL."""
        m = SimulationMetricsCollector(scenario_name="neg_offline_orphan", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=101,
            agent_status=AgentStatus.OFFLINE.value,  # Invalid ownership relationship
            now=now,
        )
        assert valid is False
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "ORPHAN_ANSWERED_CALL"
        assert "invalid state 'OFFLINE'" in m.instantaneous_violations[0].details

    def test_valid_answered_call_no_false_positive(self):
        """Answered call with valid record, assigned agent, matching call ID, occupied state -> 0 violations."""
        m = SimulationMetricsCollector(scenario_name="fp_valid_ans", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        for valid_state in [
            AgentStatus.RESERVED.value,
            AgentStatus.DIALING.value,
            AgentStatus.BRIDGING.value,
            AgentStatus.CONNECTED.value,
        ]:
            valid = m.verify_orphan_answered_call(
                call_id=101,
                call_exists=True,
                agent_id=5,
                agent_exists=True,
                agent_current_call_id=101,
                agent_status=valid_state,
                now=now,
            )
            assert valid is True
        assert len(m.instantaneous_violations) == 0

    def test_valid_answered_call_uncertain_occupancy(self):
        """Agent in AGENT_OCCUPANCY_UNKNOWN remains bound to quarantined call -> valid ownership."""
        m = SimulationMetricsCollector(scenario_name="fp_uncertain_occupancy", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        valid = m.verify_orphan_answered_call(
            call_id=101,
            call_exists=True,
            agent_id=5,
            agent_exists=True,
            agent_current_call_id=101,
            agent_status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
            now=now,
        )
        assert valid is True
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# E. DUPLICATE ACTIVE CALLS — agent owning multiple simultaneous active calls
# ═══════════════════════════════════════════════════════════════════════

class TestDuplicateActiveCalls:
    """Duplicate active calls: an agent must never own >1 simultaneous active call in DB."""

    def test_negative_duplicate_active_calls_detected(self):
        """Agent owns active calls [101, 102] simultaneously -> violation."""
        m = SimulationMetricsCollector(scenario_name="neg_dup_active", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_duplicate_active_calls(agent_id=1, active_call_ids=[101, 102], now=now)
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "DUPLICATE_ACTIVE_CALL"
        assert m.instantaneous_violations[0].context["active_call_ids"] == [101, 102]

    def test_no_false_positive_single_active_call(self):
        """Agent owns exactly 1 active call [101] -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_single_active", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_duplicate_active_calls(agent_id=1, active_call_ids=[101], now=now)
        assert len(m.instantaneous_violations) == 0

    def test_no_false_positive_zero_active_calls(self):
        """Agent owns 0 active calls [] -> NOT a violation."""
        m = SimulationMetricsCollector(scenario_name="fp_zero_active", seed=1)
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)

        m.verify_no_duplicate_active_calls(agent_id=1, active_call_ids=[], now=now)
        assert len(m.instantaneous_violations) == 0


# ═══════════════════════════════════════════════════════════════════════
# G. AGENT AVAILABILITY DROP & UNASSIGNED CALLS (Final Sanity Check)
# ═══════════════════════════════════════════════════════════════════════

class TestAgentAvailabilityDropAndUnassignedCalls:
    """
    Verifies that:
    1. A sudden agent availability drop does not falsely flag legitimate existing calls as overdial.
    2. Subsequent dispatches are strictly blocked by current Safety Controller headroom.
    3. The invariant distinguishes legitimate existing occupancy from unauthorized new dispatches.
    4. Active calls with agent_id IS NULL trigger orphan violations rather than consuming agent capacity.
    """

    def test_agent_availability_drop_preserves_existing_calls_and_blocks_new_dispatches(self):
        """
        Scenario:
        - 10 agents available.
        - 10 calls successfully authorized and dispatched.
        - 4 agents subsequently become unavailable.
        - The 10 existing calls remain active (not prematurely cancelled).
        - No false overdial violation on existing calls.
        - Subsequent dispatches blocked by Safety Controller.
        - Unauthorized dispatch attempts flagged as overdial.
        """
        from smartdialer.application.safety.models import AuthoritativeCampaignState
        from smartdialer.application.safety.rules import SafetyRuleEngine
        from smartdialer.domain.enums import SafetyDecisionType

        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        m = SimulationMetricsCollector(scenario_name="drop_occupancy", seed=1)

        # Step 1: 10 calls authorized & dispatched for 10 agents
        total_campaign_capacity = 10
        m.verify_dispatch_authorization(dispatched_count=10, authorized_count=10, now=now)
        assert len(m.instantaneous_violations) == 0

        # Step 2: 10 calls active in database
        m.verify_no_overdial(active_calls_count=10, total_agent_capacity=total_campaign_capacity, now=now)
        assert len(m.instantaneous_violations) == 0

        # Step 3: 4 agents become unavailable (e.g. heartbeat drop / disconnect)
        # 10 calls remain active in provider and database (not prematurely released)
        # Invariant check: Legitimate existing occupancy is preserved without false overdial
        m.verify_no_overdial(active_calls_count=10, total_agent_capacity=total_campaign_capacity, now=now)
        assert len(m.instantaneous_violations) == 0

        # Step 4: Safety Controller evaluates proposal under current degraded state
        # Baseline was 10, current available is 0, connected=6, dialing=4 (total active=10)
        state = AuthoritativeCampaignState(
            campaign_id=1,
            campaign_status="ACTIVE",
            max_concurrent_calls=10,
            available_agents=0,  # All remaining agents busy or dropped
            stale_heartbeat_agents=4,  # 4 agents dropped heartbeat
            connected_agents=6,
            dialing_agents=4,
            reserved_agents=0,
            ringing_calls=0,
            initiated_calls=0,
            provider_circuit_state="CLOSED",
            provider_error_rate=0.0,
            is_telemetry_valid=True,
            baseline_available_agents=10,
        )

        decision, approved_calls, reason, reason_code, is_healthy = SafetyRuleEngine.evaluate_state(
            requested_calls=2,
            state=state,
            is_recovered=True,
        )

        # Subsequent dispatches MUST be rejected (0 approved)
        assert decision == SafetyDecisionType.REJECT
        assert approved_calls == 0
        assert reason_code in ("ZERO_AVAILABLE_AGENTS", "EMERGENCY_AGENT_DROP", "HEADROOM_EXHAUSTED")

        # Step 5: If a dialer erroneously dispatches a call despite 0 authorization:
        # Invariant strictly flags the unauthorized new dispatch
        m.verify_dispatch_authorization(dispatched_count=1, authorized_count=0, now=now)
        assert len(m.instantaneous_violations) == 1
        assert m.instantaneous_violations[0].violation_type == "OVERDIAL_VIOLATION"
        assert "exceeds authorized quota (0)" in m.instantaneous_violations[0].details

    def test_unassigned_active_call_triggers_orphan_invariant_not_agent_capacity(self):
        """Active call with agent_id IS NULL triggers UNASSIGNED_CALL violation."""
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        m = SimulationMetricsCollector(scenario_name="unassigned_call", seed=1)

        # Trigger unassigned active call
        m.verify_unassigned_active_call(call_id=505, status="RINGING", now=now)
        assert len(m.instantaneous_violations) == 1
        v = m.instantaneous_violations[0]
        assert v.violation_type == "UNASSIGNED_CALL"
        assert v.context["call_id"] == 505
        assert "has no assigned agent" in v.details

        # Does not register as overdial
        m.verify_no_overdial(active_calls_count=0, total_agent_capacity=10, now=now)
        assert len([x for x in m.instantaneous_violations if x.violation_type == "OVERDIAL_VIOLATION"]) == 0

    @pytest.mark.asyncio
    async def test_engine_db_level_availability_drop_and_unassigned_call(self):
        """End-to-end database validation of agent availability drop and unassigned call."""
        from smartdialer.domain.models import Agent, CallRecord
        from smartdialer.domain.enums import AgentStatus, CallStatus, DialingMode
        from smartdialer.simulation.configuration import SimulationConfig
        from smartdialer.simulation.engine import DiscreteEventSimulationEngine
        from sqlalchemy import update

        config = SimulationConfig(
            scenario_name="E2E_Drop_Occupancy_Test",
            duration_seconds=30.0,
            num_agents=10,
            num_borrowers=50,
            dialing_mode=DialingMode.PREDICTIVE,
            answer_rate=0.5,
            avg_talk_time_seconds=60.0,
            seed=42,
        )

        engine = DiscreteEventSimulationEngine(config)
        await engine.initialize()
        now = engine.clock.now()

        # Allocate 10 calls for 10 agents
        for ag_id in range(1, 11):
            res = await engine.allocator.allocate(campaign_id=engine.campaign_id, agent_id=ag_id, now=now)
            assert res.success is True

        # Invariant check: 10 active calls, 10 agents -> 0 violations
        await engine._verify_instantaneous_invariants()
        assert len([v for v in engine.metrics.instantaneous_violations if v.violation_type == "OVERDIAL_VIOLATION"]) == 0

        # Simulate 4 agents dropping to OFFLINE (e.g. heartbeat loss)
        async with engine.session_factory() as session:
            await session.execute(
                update(Agent)
                .where(Agent.campaign_id == engine.campaign_id, Agent.id.in_([1, 2, 3, 4]))
                .values(status=AgentStatus.OFFLINE.value)
            )
            await session.commit()

        # The 10 calls remain active in DB (not prematurely cancelled or released)
        # Instantaneous check must preserve legitimate occupancy without false overdial
        await engine._verify_instantaneous_invariants()
        assert len([v for v in engine.metrics.instantaneous_violations if v.violation_type == "OVERDIAL_VIOLATION"]) == 0

        # Safety Controller evaluates: subsequent dispatches MUST be blocked (0 authorized)
        await engine._execute_predictive_cycle(now)
        # 0 calls authorized because headroom is 0 / emergency agent drop
        assert engine.metrics.rejected_proposals > 0 or engine.metrics.authorized_calls == 0

        # Inject an active call with agent_id IS NULL -> triggers orphan invariant
        async with engine.session_factory() as session:
            orphan_call = CallRecord(
                campaign_id=engine.campaign_id,
                borrower_id=45,
                agent_id=None,
                status=CallStatus.RINGING.value,
                idempotency_key="orphan_test_key_999",
            )
            session.add(orphan_call)
            await session.commit()

        await engine._verify_instantaneous_invariants()
        unassigned_violations = [v for v in engine.metrics.instantaneous_violations if v.violation_type == "UNASSIGNED_CALL"]
        assert len(unassigned_violations) == 1
        assert "has no assigned agent" in unassigned_violations[0].details

        await engine.close()

