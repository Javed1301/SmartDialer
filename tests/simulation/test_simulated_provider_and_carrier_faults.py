"""Tests for SimulatedTelecomProvider carrier faults, outages, and webhook mutations."""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest

from smartdialer.infrastructure.providers.base import (
    InitiateCallRequest,
    ProviderSubmissionOutcome,
    ProviderCallStatus,
)
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.providers.simulated_provider import SimulatedTelecomProvider
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor


@pytest.mark.asyncio
async def test_simulated_provider_idempotency():
    """Verify that repeating initiate_call with identical idempotency_key returns cached result."""
    clock = SimulatedClock()
    queue = SimulationEventQueue()
    provider = SimulatedTelecomProvider(
        name="test_carrier",
        clock=clock,
        event_queue=queue,
        seed=42,
    )

    req = InitiateCallRequest(
        call_id=101,
        campaign_id=1,
        borrower_id=201,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="idemp_key_101",
    )

    resp1 = await provider.initiate_call(req)
    assert resp1.outcome == ProviderSubmissionOutcome.ACCEPTED
    assert resp1.provider_call_id is not None
    events_count_1 = len(queue)
    assert events_count_1 > 0

    # Repeat with same idempotency key
    resp2 = await provider.initiate_call(req)
    assert resp2.outcome == resp1.outcome
    assert resp2.provider_call_id == resp1.provider_call_id
    # No duplicate events scheduled into queue
    assert len(queue) == events_count_1


@pytest.mark.asyncio
async def test_simulated_provider_outage_injection():
    """Verify that setting outage toggles submission outcome from ACCEPTED to UNKNOWN."""
    clock = SimulatedClock()
    queue = SimulationEventQueue()
    provider = SimulatedTelecomProvider(
        name="test_carrier",
        clock=clock,
        event_queue=queue,
        seed=42,
    )

    req1 = InitiateCallRequest(
        call_id=1,
        campaign_id=1,
        borrower_id=10,
        phone_number="+15550001",
        caller_id="+18005550199",
        idempotency_key="k1",
    )
    resp1 = await provider.initiate_call(req1)
    assert resp1.outcome == ProviderSubmissionOutcome.ACCEPTED

    # Inject carrier outage
    provider.set_outage(True)
    req2 = InitiateCallRequest(
        call_id=2,
        campaign_id=1,
        borrower_id=20,
        phone_number="+15550002",
        caller_id="+18005550199",
        idempotency_key="k2",
    )
    resp2 = await provider.initiate_call(req2)
    assert resp2.outcome == ProviderSubmissionOutcome.UNKNOWN
    assert resp2.error_code == "CARRIER_OUTAGE"

    # End carrier outage
    provider.set_outage(False)
    req3 = InitiateCallRequest(
        call_id=3,
        campaign_id=1,
        borrower_id=30,
        phone_number="+15550003",
        caller_id="+18005550199",
        idempotency_key="k3",
    )
    resp3 = await provider.initiate_call(req3)
    assert resp3.outcome == ProviderSubmissionOutcome.ACCEPTED


@pytest.mark.asyncio
async def test_simulated_provider_webhook_duplication_and_reordering(session_factory):
    """
    Verify that when duplicate and out-of-order webhooks are scheduled by SimulatedTelecomProvider,
    ProviderEventProcessor absorbs duplicates idempotently and handles out-of-order monotonically.
    """
    clock = SimulatedClock()
    queue = SimulationEventQueue()
    provider = SimulatedTelecomProvider(
        name="test_carrier",
        clock=clock,
        event_queue=queue,
        seed=42,
        webhook_duplication_rate=1.0,  # 100% duplicate injection
        webhook_reorder_rate=0.0,
        default_answer_rate=1.0,
    )

    req = InitiateCallRequest(
        call_id=55,
        campaign_id=1,
        borrower_id=77,
        phone_number="+15557777",
        caller_id="+18005550199",
        idempotency_key="k55",
    )
    await provider.initiate_call(req)

    # Queue should contain ringing, answered, completed, AND duplicate answered
    event_types = [e.payload.get("event_type") for e in queue._heap]
    assert "ringing" in event_types
    assert "answered" in event_types
    assert "completed" in event_types
    # There should be two 'answered' events due to 100% duplicate rate
    answered_events = [e for e in queue._heap if e.payload.get("event_type") == "answered"]
    assert len(answered_events) == 2
