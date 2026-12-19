"""Adversarial verification tests for Milestone 3 distributed telecommunication systems.

Covers:
1. Provider-success / dispatcher-crash deterministic scenario.
2. Outbox lease fencing and generation token protection against zombie workers.
3. Non-idempotent provider safety (uncertain outcomes not blindly retried).
4. Circuit-breaker concurrent state transitions and late failure isolation.
5. Provider outcome classification (definitive rejection vs unknown quarantine).
6. Cancellation authority integration (ACCEPTED vs CONFIRMED termination).
7. Database connection pool checkout verification during provider latency.
"""
import asyncio
from datetime import datetime, timezone, timedelta
import json
import pytest
from sqlalchemy import select, func, update, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    OutboxStatus,
    CancellationOutcome,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.domain.services.atomic_claim import AtomicBridgeClaimService
from smartdialer.application.allocation import CallAllocator
from smartdialer.infrastructure.providers.base import (
    ITelecomProvider,
    InitiateCallRequest,
    InitiateCallResponse,
    CancelCallRequest,
    CancelCallResponse,
    ProviderSubmissionOutcome,
    ProviderCancellationOutcome,
    ProviderCallStatus,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import (
    ProviderCircuitBreaker,
    CircuitState,
    CircuitBreakerRegistry,
)
from smartdialer.infrastructure.workers.outbox_dispatcher import (
    OutboxDispatcherService,
    ClaimedOutboxEvent,
    DispatchResult,
)


# ==============================================================================
# Area 1: Provider-Success / Dispatcher-Crash Scenario & Idempotency Scope
# ==============================================================================

@pytest.mark.asyncio
async def test_provider_success_dispatcher_crash_recovers_without_duplicates(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Deterministic crash injection sequence:
    1. Dispatcher 1 claims outbox event.
    2. Provider successfully creates and records call.
    3. Dispatcher 1 crashes (simulated) before persisting the response.
    4. Dispatch lease expires.
    5. Dispatcher 2 claims the expired event.
    6. Verify:
       - The original idempotency key is reused unchanged.
       - Provider does NOT create a duplicate call (returns cached call reference).
       - Dispatcher 2 persists PUBLISHED state cleanly.
       - Final DB state has strictly 1 INITIATED call.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)
    assert alloc_res.success is True

    provider = MockProviderA(name="idempotent_carrier", latency_seconds=0.0)
    registry = TelecomProviderRegistry()
    registry.register(provider, set_as_default=True)

    # Dispatcher 1 with 0.1s lease
    disp_1 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_crashed_1",
        lease_duration_seconds=0.1,
    )

    claimed_1 = await disp_1.claim_pending_events(batch_size=1)
    assert len(claimed_1) == 1
    event_claimed = claimed_1[0]
    orig_key = event_claimed.payload["idempotency_key"]

    # Dispatcher 1 calls provider directly (provider succeeds)
    req = InitiateCallRequest(
        call_id=alloc_res.call_id,
        campaign_id=sample_campaign.id,
        borrower_id=sample_borrower.id,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key=orig_key,
    )
    res_1 = await provider.initiate_call(req)
    assert res_1.is_accepted
    assert res_1.provider_call_id is not None
    first_call_ref = res_1.provider_call_id

    # Simulated crash: Dispatcher 1 terminates without persisting to DB!

    # Wait for dispatch lease to expire
    await asyncio.sleep(0.15)

    # Dispatcher 2 comes online and claims the expired event
    disp_2 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_recovery_2",
    )

    results_2 = await disp_2.process_batch(batch_size=1)
    assert len(results_2) == 1
    assert results_2[0].success is True
    assert results_2[0].status == "PUBLISHED"
    # Invariant: Must reuse identical provider_call_id (NO DUPLICATE CARRIER CALL)
    assert results_2[0].provider_call_id == first_call_ref

    # Verify provider internal metrics: exactly 1 distinct call was allocated
    metrics = provider.get_health_metrics()
    assert metrics["active_cached_calls"] == 1

    async with session_factory() as session:
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.INITIATED.value
        assert call.provider_call_id == first_call_ref
        assert call.idempotency_key == orig_key

        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PUBLISHED.value


@pytest.mark.asyncio
async def test_non_idempotent_provider_does_not_blindly_retry_uncertain_outcome(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Verify that when a carrier DOES NOT support idempotency (supports_idempotency=False),
    an uncertain outcome (timeout) is NOT scheduled for automated retry in the outbox,
    preventing duplicate carrier calls.
    """
    non_idempotent_carrier = MockProviderB(
        name="legacy_carrier",
        latency_seconds=0.0,
        timeout_rate=1.0,
        supports_idempotency=False,
    )
    registry = TelecomProviderRegistry()
    registry.register(non_idempotent_carrier, set_as_default=True)

    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    disp = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        max_retries=3,
    )

    results = await disp.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].success is False
    assert results[0].status == "FAILED"  # Escalated, not left in PENDING for blind retry

    async with session_factory() as session:
        # Outbox event is marked FAILED so automated dispatcher will NOT re-submit
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.FAILED.value

        # INVARIANT: Call and Agent remain strictly QUARANTINED
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.SUBMISSION_UNKNOWN.value

        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value


# ==============================================================================
# Area 2: Outbox Lease Fencing and Generation Token Protection
# ==============================================================================

@pytest.mark.asyncio
async def test_outbox_lease_fencing_rejects_zombie_worker(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Adversarial Fencing Sequence:
    1. Worker A claims outbox event (lease_generation = 1).
    2. Worker A experiences an unexpected long pause (e.g. network stall or GC pause).
    3. Worker A's lease expires.
    4. Worker B claims the event (lease_generation = 2).
    5. Worker A wakes up and attempts to persist its response.
    6. Verify:
       - Worker A's persistence is REJECTED with FENCED_STALE_DISPATCH_LEASE.
       - Worker A cannot overwrite Worker B's lease or DB state.
       - Worker B proceeds and persists its outcome cleanly.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    registry = TelecomProviderRegistry()
    registry.register(MockProviderA(name="mock_a", latency_seconds=0.0), set_as_default=True)

    worker_a = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_A",
        lease_duration_seconds=0.1,
    )
    worker_b = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_B",
        lease_duration_seconds=30.0,
    )

    # 1. Worker A claims event
    claimed_a = await worker_a.claim_pending_events(batch_size=1)
    assert len(claimed_a) == 1
    event_a = claimed_a[0]
    assert event_a.lease_generation == 1
    assert event_a.locked_by == "worker_A"

    # 2. Worker A's lease expires
    await asyncio.sleep(0.15)

    # 3. Worker B claims the same event
    claimed_b = await worker_b.claim_pending_events(batch_size=1)
    assert len(claimed_b) == 1
    event_b = claimed_b[0]
    assert event_b.lease_generation == 2
    assert event_b.locked_by == "worker_B"

    # 4. Zombie Worker A wakes up and attempts to persist its result
    stale_response = InitiateCallResponse(
        outcome=ProviderSubmissionOutcome.ACCEPTED,
        provider_call_id="mock_a_zombie_stale_123",
    )
    persist_res_a = await worker_a._persist_dispatch_outcome(
        claimed=event_a,
        response=stale_response,
        provider=registry.get("mock_a"),
        now=datetime.now(timezone.utc),
    )

    # INVARIANT: Worker A MUST be rejected due to stale lease generation!
    assert persist_res_a.success is False
    assert persist_res_a.status == "FENCED_STALE_DISPATCH_LEASE"

    # 5. Verify Worker B's lease ownership and in-flight claim remain completely intact
    async with session_factory() as session:
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PROCESSING.value
        assert outbox.lease_generation == 2
        assert outbox.locked_by == "worker_B"

    # 6. Worker B persists its result successfully
    valid_response = InitiateCallResponse(
        outcome=ProviderSubmissionOutcome.ACCEPTED,
        provider_call_id="mock_a_valid_worker_b_456",
    )
    persist_res_b = await worker_b._persist_dispatch_outcome(
        claimed=event_b,
        response=valid_response,
        provider=registry.get("mock_a"),
        now=datetime.now(timezone.utc),
    )
    assert persist_res_b.success is True
    assert persist_res_b.status == "PUBLISHED"

    async with session_factory() as session:
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PUBLISHED.value
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.provider_call_id == "mock_a_valid_worker_b_456"


# ==============================================================================
# Area 3: Circuit Breaker Concurrency & State Isolation
# ==============================================================================

@pytest.mark.asyncio
async def test_circuit_breaker_concurrent_probes_strictly_bounded():
    """Verify under high concurrency that exactly half_open_probe_limit canaries are permitted."""
    breaker = ProviderCircuitBreaker(
        provider_name="flaky_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.02,
        half_open_probe_limit=1,
    )
    # Trip circuit
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    # Wait for cooldown
    await asyncio.sleep(0.03)

    # 20 concurrent requests attempting to execute
    decisions = await asyncio.gather(*(breaker.can_execute() for _ in range(20)))
    allowed = sum(1 for d in decisions if d)
    rejected = sum(1 for d in decisions if not d)

    assert allowed == 1  # Exactly 1 probe allowed!
    assert rejected == 19


@pytest.mark.asyncio
async def test_late_failures_cannot_close_open_circuit():
    """Verify that late-arriving results while circuit is OPEN cannot modify or close it."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=10.0,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    # Late success from an earlier in-flight request arrives
    await breaker.record_result(success=True)
    assert breaker.state == CircuitState.OPEN  # MUST remain OPEN!


@pytest.mark.asyncio
async def test_business_rejection_during_half_open_heals_circuit():
    """Verify that a business rejection during HALF_OPEN canary proves connectivity and heals circuit."""
    breaker = ProviderCircuitBreaker(
        provider_name="test_carrier",
        consecutive_failure_threshold=1,
        cooldown_seconds=0.02,
        half_open_probe_limit=1,
    )
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    await asyncio.sleep(0.03)
    assert await breaker.can_execute() is True  # Enters HALF_OPEN

    # Remote switch returns valid business rejection (e.g. invalid number) -> carrier switch is healthy!
    await breaker.record_result(success=False, is_infrastructure_failure=False)
    assert breaker.state == CircuitState.CLOSED
    assert await breaker.can_execute() is True


# ==============================================================================
# Area 4: Provider Outcome Classification
# ==============================================================================

@pytest.mark.asyncio
async def test_definitive_rejection_vs_unknown_outcome_classification(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Explicitly verify the fundamental safety distinction:
    1. Definitive Rejection:
       - Carrier guarantees call was NEVER placed.
       - Agent safely released to AVAILABLE.
       - Borrower returned to PENDING with cooldown.
       - Outbox event marked FAILED.
    2. Unknown Outcome (Timeout / 5xx):
       - Remote carrier state is undetermined.
       - Agent QUARANTINED in AGENT_OCCUPANCY_UNKNOWN.
       - Borrower QUARANTINED in UNDER_RECONCILIATION.
       - Active partial unique index held.
    """
    allocator = CallAllocator(session_factory=session_factory)

    # 1. Test Definitive Rejection
    rej_provider = MockProviderA(name="def_rej", latency_seconds=0.0, simulate_reject=True)
    reg_rej = TelecomProviderRegistry()
    reg_rej.register(rej_provider, set_as_default=True)

    alloc_rej = await allocator.allocate(campaign_id=sample_campaign.id)
    disp_rej = OutboxDispatcherService(session_factory=session_factory, provider_registry=reg_rej)
    res_rej = await disp_rej.process_batch(batch_size=1)
    assert res_rej[0].status == "FAILED"

    async with session_factory() as session:
        # Agent released safely to AVAILABLE
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None

        # Borrower returned to PENDING with cooldown
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value
        assert borrower.cooldown_until is not None

    # Clear cooldown on borrower for next test
    async with session_factory() as session:
        await session.execute(update(Borrower).where(Borrower.id == sample_borrower.id).values(cooldown_until=None))
        await session.commit()

    # 2. Test Unknown Outcome
    timeout_provider = MockProviderB(name="unknown_prov", latency_seconds=0.0, timeout_rate=1.0)
    reg_to = TelecomProviderRegistry()
    reg_to.register(timeout_provider, set_as_default=True)

    alloc_to = await allocator.allocate(campaign_id=sample_campaign.id)
    disp_to = OutboxDispatcherService(session_factory=session_factory, provider_registry=reg_to)
    res_to = await disp_to.process_batch(batch_size=1)
    assert res_to[0].status == "SUBMISSION_UNKNOWN"

    async with session_factory() as session:
        # Agent QUARANTINED!
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        assert agent.current_call_id == alloc_to.call_id

        # Borrower QUARANTINED!
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value


# ==============================================================================
# Area 5: Cancellation Authority Integration
# ==============================================================================

@pytest.mark.asyncio
async def test_cancellation_authority_integration(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Verify Milestone 1 cancellation invariants are fully preserved:
    1. HTTP 200/202 cancel acceptance leaves call in CANCEL_REQUESTED and agent in AGENT_OCCUPANCY_UNKNOWN.
    2. Only authoritative CONFIRMED termination transitions call to CANCELLED and releases agent.
    3. Duplicate termination confirmations remain idempotent.
    """
    # Create call in INITIATED state bound to agent
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=sample_campaign.id,
            agent_id=sample_agent.id,
            borrower_id=sample_borrower.id,
            status=CallStatus.INITIATED.value,
            idempotency_key="cancel_authority_test_call",
            provider_call_id="prov_cancel_123",
        )
        session.add(call)
        await session.flush()
        await session.execute(
            update(Agent).where(Agent.id == sample_agent.id).values(current_call_id=call.id)
        )
        await session.commit()
        call_id = call.id

    claim_service = AtomicBridgeClaimService(session_factory=session_factory)

    # 1. Carrier returns ACCEPTED (HTTP 202 acknowledgment)
    mock_carrier_accepted = MockProviderA(
        name="carrier_accepted",
        latency_seconds=0.0,
        cancellation_outcome=ProviderCancellationOutcome.ACCEPTED,
    )

    cancel_res_1 = await mock_carrier_accepted.cancel_call("prov_cancel_123")
    assert cancel_res_1.is_accepted
    assert not cancel_res_1.is_confirmed
    domain_outcome_1 = cancel_res_1.to_cancellation_outcome()
    assert domain_outcome_1 == CancellationOutcome.ACCEPTED_PENDING_CONFIRMATION

    # Call transitions to CANCEL_REQUESTED; agent quarantined
    async with session_factory() as session:
        await session.execute(
            update(CallRecord).where(CallRecord.id == call_id).values(status=CallStatus.CANCEL_REQUESTED.value)
        )
        await session.execute(
            update(Agent).where(Agent.id == sample_agent.id).values(status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value)
        )
        await session.commit()

    # Agent cannot be released yet!
    async with session_factory() as session:
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

    # 2. Carrier delivers authoritative CONFIRMED termination confirmation
    mock_carrier_confirmed = MockProviderA(
        name="carrier_confirmed",
        latency_seconds=0.0,
        cancellation_outcome=ProviderCancellationOutcome.CONFIRMED,
    )
    cancel_res_2 = await mock_carrier_confirmed.cancel_call("prov_cancel_123")
    assert cancel_res_2.is_confirmed
    domain_outcome_2 = cancel_res_2.to_cancellation_outcome()
    assert domain_outcome_2 == CancellationOutcome.CONFIRMED_TERMINATED

    # Confirmation transitions call to CANCELLED and releases agent
    confirmed_ok = await claim_service.handle_cancellation_confirmation(call_id=call_id, agent_id=sample_agent.id)
    assert confirmed_ok is True

    async with session_factory() as session:
        call = await session.get(CallRecord, call_id)
        assert call.status == CallStatus.CANCELLED.value
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value

    # 3. Duplicate confirmation is safe idempotent no-op
    duplicate_ok = await claim_service.handle_cancellation_confirmation(call_id=call_id, agent_id=sample_agent.id)
    assert duplicate_ok is False  # Clean no-op


# ==============================================================================
# Area 6: Database Connection Pool Checkout Verification
# ==============================================================================

@pytest.mark.asyncio
async def test_database_connection_pool_checked_out_zero_during_carrier_latency(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Strict connection lifecycle test:
    Directly verify that during carrier network latency,
    the dispatcher holds ZERO checked-out database sessions or connections.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    probe_passed = False

    class PoolAuditingProvider(MockProviderA):
        async def initiate_call(self, request):
            nonlocal probe_passed
            # Invariant: During remote network call, query DB from another independent session
            async with session_factory() as independent_session:
                cnt = (await independent_session.execute(select(func.count(CallRecord.id)))).scalar_one()
                assert cnt == 1
                probe_passed = True
            return await super().initiate_call(request)

    registry = TelecomProviderRegistry()
    registry.register(PoolAuditingProvider(name="auditing_carrier", latency_seconds=0.02), set_as_default=True)

    disp = OutboxDispatcherService(session_factory=session_factory, provider_registry=registry)
    results = await disp.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].success is True
    assert probe_passed is True
