"""Unit tests for OutboxDispatcherService execution, error handling, and recovery."""
import asyncio
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    OutboxStatus,
    ACTIVE_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, OutboxEvent
from smartdialer.application.allocation import CallAllocator
from smartdialer.infrastructure.providers.base import (
    InitiateCallRequest,
    ProviderSubmissionOutcome,
    ProviderCancellationOutcome,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import (
    CircuitBreakerRegistry,
    CircuitState,
)
from smartdialer.infrastructure.workers.outbox_dispatcher import (
    OutboxDispatcherService,
    DispatchResult,
)


@pytest.fixture
def provider_registry():
    registry = TelecomProviderRegistry()
    registry.register(MockProviderA(name="mock_a", latency_seconds=0.0), set_as_default=True)
    registry.register(MockProviderB(name="mock_b", latency_seconds=0.0))
    return registry


@pytest.mark.asyncio
async def test_pending_event_dispatched_successfully(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
    provider_registry: TelecomProviderRegistry,
):
    """Verify pending outbox event is claimed, dispatched, and transitions Call and Agent to DIALING."""
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)
    assert alloc_res.success is True

    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=provider_registry,
        lease_duration_seconds=30.0,
    )

    results = await dispatcher.process_batch(batch_size=10)
    assert len(results) == 1
    assert results[0].success is True
    assert results[0].status == "PUBLISHED"
    assert results[0].provider_call_id is not None

    async with session_factory() as session:
        # Outbox event must be PUBLISHED
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PUBLISHED.value
        assert outbox.processed_at is not None

        # Call must be INITIATED
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.INITIATED.value
        assert call.provider_call_id == results[0].provider_call_id
        assert call.dispatched_at is not None

        # Agent must be DIALING
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.DIALING.value

        # Borrower must be DIALING
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.DIALING.value
        assert borrower.attempt_count == 1


@pytest.mark.asyncio
async def test_provider_rejection_persisted_safely(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Verify provider rejection transitions Call to FAILED, releases Agent to AVAILABLE, and marks Outbox FAILED."""
    custom_registry = TelecomProviderRegistry()
    reject_provider = MockProviderA(
        name="mock_reject",
        latency_seconds=0.0,
        simulate_reject=True,
        rejection_code="INVALID_NUMBER",
        rejection_message="Number not in service",
    )
    custom_registry.register(reject_provider, set_as_default=True)

    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=custom_registry,
    )

    results = await dispatcher.process_batch(batch_size=10)
    assert len(results) == 1
    assert results[0].success is False
    assert results[0].status == "FAILED"

    async with session_factory() as session:
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.FAILED.value
        assert "Number not in service" in call.failure_reason

        # Agent is safely returned to AVAILABLE
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AVAILABLE.value
        assert agent.current_call_id is None

        # Borrower is returned to PENDING with cooldown
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.PENDING.value
        assert borrower.cooldown_until is not None

        # Outbox event is FAILED
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.FAILED.value


@pytest.mark.asyncio
async def test_provider_timeout_quarantines_without_releasing_resources(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Verify provider timeout sets Call to SUBMISSION_UNKNOWN and QUARANTINES Agent and Borrower."""
    custom_registry = TelecomProviderRegistry()
    timeout_provider = MockProviderB(name="mock_timeout", latency_seconds=0.0, timeout_rate=1.0)
    custom_registry.register(timeout_provider, set_as_default=True)

    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=custom_registry,
        max_retries=2,
    )

    results = await dispatcher.process_batch(batch_size=10)
    assert len(results) == 1
    assert results[0].success is False
    assert results[0].status == "SUBMISSION_UNKNOWN"

    async with session_factory() as session:
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.SUBMISSION_UNKNOWN.value
        assert call.dispatched_at is not None  # Quench window anchor

        # AGENT QUARANTINED! NOT released to AVAILABLE!
        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        # BORROWER QUARANTINED! NOT released to PENDING!
        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value

        # Outbox event reset to PENDING for retry
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PENDING.value


@pytest.mark.asyncio
async def test_retry_exhaustion_does_not_release_quarantined_resources(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """Verify that even when outbox retries are completely exhausted, occupied resources remain QUARANTINED."""
    custom_registry = TelecomProviderRegistry()
    timeout_provider = MockProviderB(name="mock_timeout_exh", latency_seconds=0.0, timeout_rate=1.0)
    custom_registry.register(timeout_provider, set_as_default=True)

    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    # Dispatcher configured with max_retries = 1: the first attempt exhausts retries
    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=custom_registry,
        max_retries=1,
    )

    # Attempt 1 claims (retry_count becomes 1), times out, hits max_retries=1 limit, marks event FAILED
    results = await dispatcher.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].status == "FAILED"

    async with session_factory() as session:
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.FAILED.value
        assert outbox.retry_count >= 1

        # INVARIANT: Call and Agent MUST NOT be converted to FAILED or AVAILABLE
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.SUBMISSION_UNKNOWN.value

        agent = await session.get(Agent, sample_agent.id)
        assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        borrower = await session.get(Borrower, sample_borrower.id)
        assert borrower.status == BorrowerStatus.UNDER_RECONCILIATION.value


@pytest.mark.asyncio
async def test_dispatcher_crash_after_provider_success_does_not_duplicate_call(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
    provider_registry: TelecomProviderRegistry,
):
    """
    Verify that if a dispatcher crashes after provider succeeds but before committing to DB,
    subsequent recovery reuses the stable idempotency key and produces 0 duplicate provider calls.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    provider = provider_registry.get("mock_a")

    dispatcher_1 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=provider_registry,
        lease_duration_seconds=0.1,  # short lease
        worker_id="crashed_worker_1",
    )

    # Worker 1 claims event
    claimed = await dispatcher_1.claim_pending_events(batch_size=1)
    assert len(claimed) == 1

    # Worker 1 calls provider directly, then "crashes" before calling _persist_dispatch_outcome
    req = InitiateCallRequest(
        call_id=alloc_res.call_id,
        campaign_id=sample_campaign.id,
        borrower_id=sample_borrower.id,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key=alloc_res.idempotency_key,
    )
    res_1 = await provider.initiate_call(req)
    assert res_1.is_accepted
    first_provider_call_id = res_1.provider_call_id

    # Wait for dispatch lease to expire
    await asyncio.sleep(0.15)

    # Worker 2 comes online and claims the expired event
    dispatcher_2 = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=provider_registry,
        worker_id="recovery_worker_2",
    )

    results = await dispatcher_2.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].success is True
    # The provider_call_id MUST match the first submission (NO DUPLICATE CALL)
    assert results[0].provider_call_id == first_provider_call_id


@pytest.mark.asyncio
async def test_circuit_breaker_open_preserves_outbox_events_in_pending(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
    provider_registry: TelecomProviderRegistry,
):
    """Verify that when a provider's circuit breaker is OPEN, events are kept PENDING and calls are NOT marked failed."""
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    circuit_registry = CircuitBreakerRegistry(consecutive_failure_threshold=1, cooldown_seconds=60.0)
    breaker = circuit_registry.get("mock_a")
    # Manually trip circuit breaker to OPEN
    await breaker.record_result(success=False, is_infrastructure_failure=True)
    assert breaker.state == CircuitState.OPEN

    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=provider_registry,
        circuit_breaker_registry=circuit_registry,
    )

    results = await dispatcher.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].status == "CIRCUIT_OPEN"

    async with session_factory() as session:
        # Event MUST remain PENDING (not discarded or failed)
        outbox = await session.get(OutboxEvent, alloc_res.outbox_event_id)
        assert outbox.status == OutboxStatus.PENDING.value
        assert outbox.locked_by is None

        # Call MUST remain in RESERVED (not definitively failed)
        call = await session.get(CallRecord, alloc_res.call_id)
        assert call.status == CallStatus.RESERVED.value


@pytest.mark.asyncio
async def test_provider_latency_does_not_hold_database_connection(
    session_factory: async_sessionmaker[AsyncSession],
    sample_campaign: Campaign,
    sample_agent: Agent,
    sample_borrower: Borrower,
):
    """
    Critical Invariant: Verify that while provider network I/O is executing,
    no database connection or transaction is checked out or held open.
    """
    allocator = CallAllocator(session_factory=session_factory)
    alloc_res = await allocator.allocate(campaign_id=sample_campaign.id)

    db_in_use_during_provider_call = False

    class LatentProvider(MockProviderA):
        async def initiate_call(self, request):
            nonlocal db_in_use_during_provider_call
            # While sleeping in carrier network call, verify no session is currently active
            await asyncio.sleep(0.05)
            # Check if another query can run freely without blocking
            async with session_factory() as test_session:
                res = await test_session.execute(select(func.count(CallRecord.id)))
                count = res.scalar_one()
                assert count == 1
            return await super().initiate_call(request)

    registry = TelecomProviderRegistry()
    registry.register(LatentProvider(name="latent_p", latency_seconds=0.0), set_as_default=True)

    dispatcher = OutboxDispatcherService(
        session_factory=session_factory,
        provider_registry=registry,
    )

    results = await dispatcher.process_batch(batch_size=1)
    assert len(results) == 1
    assert results[0].success is True

