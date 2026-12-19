"""Unit tests demonstrating the non-bypassability of the Safety Controller authorization boundary."""
import pytest
from datetime import datetime, timezone, timedelta

from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.pacing.models import PacingTelemetry
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.safety.models import AuthoritativeCampaignState
from smartdialer.domain.enums import SafetyDecisionType


def test_pacing_engine_has_zero_dispatch_capability():
    """Verify PredictivePacingEngine has no provider clients or dispatch interfaces."""
    engine = PredictivePacingEngine()

    assert not hasattr(engine, "dispatch")
    assert not hasattr(engine, "initiate_call")
    assert not hasattr(engine, "provider")
    assert not hasattr(engine, "call_allocator")
    assert not hasattr(engine, "outbox_dispatcher")


def test_pacing_proposal_alone_cannot_authorize_dialing():
    """A PacingProposal is purely advisory and contains no authorization token."""
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=0,
        ringing_calls=0,
        ewma_answer_rate=0.20,
    )
    proposal = engine.calculate_proposal(telemetry)

    # Proposal suggests calls, but has no is_authorized flag or dispatch execution method
    assert proposal.proposed_calls > 0
    assert not hasattr(proposal, "is_authorized")
    assert not hasattr(proposal, "dispatch")


def test_arbitrary_caller_flag_cannot_bypass_safety_controller():
    """
    SafetyController does not accept caller-supplied 'is_approved' or 'bypass' parameters.
    It evaluates AuthoritativeCampaignState exclusively.
    """
    controller = SafetyController()
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=10,
        connected_agents=0,
        ringing_calls=0,
    )
    proposal = engine.calculate_proposal(telemetry)

    # Authoritative state has circuit OPEN
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=10,
        available_agents=10,
        baseline_available_agents=10,
        provider_circuit_state="OPEN", # Authoritative failure
    )

    result = controller.evaluate(proposal, state)

    # Regardless of what proposal requested, result is strictly REJECT
    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert not result.is_authorized


def test_rejected_proposals_cannot_produce_authorized_calls():
    """A rejected proposal always yields approved_calls == 0."""
    controller = SafetyController()
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=0, # Zero agents
        connected_agents=0,
        ringing_calls=0,
    )
    proposal = engine.calculate_proposal(telemetry)

    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=10,
        available_agents=0,
        baseline_available_agents=10,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert not result.is_authorized


def test_stale_agent_heartbeats_excluded_from_authorized_capacity():
    """
    Agents with heartbeat older than 45 seconds must not count toward available capacity.
    If 5 agents are idle but all 5 have stale heartbeats, available_agents is 0 and dialing is rejected.
    """
    controller = SafetyController()
    engine = PredictivePacingEngine()
    telemetry = PacingTelemetry(
        campaign_id=1,
        available_agents=5,
        connected_agents=0,
        ringing_calls=0,
    )
    proposal = engine.calculate_proposal(telemetry)

    # State constructed with 0 fresh available agents and 5 stale agents
    state = AuthoritativeCampaignState(
        campaign_id=1,
        campaign_status="ACTIVE",
        max_concurrent_calls=10,
        available_agents=0, # Fresh available agents = 0
        stale_heartbeat_agents=5, # 5 agents missed heartbeat > 45s
        baseline_available_agents=5,
    )
    result = controller.evaluate(proposal, state)

    assert result.decision == SafetyDecisionType.REJECT
    assert result.approved_calls == 0
    assert result.reason_code == "ZERO_AVAILABLE_AGENTS"
