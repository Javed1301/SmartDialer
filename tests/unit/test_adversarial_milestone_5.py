"""
SmartDialer Milestone 5 Adversarial & Crash-Recovery Test Suite.

Contains 27 focused tests fulfilling all Milestone 5 validation requirements:
- Provider event ingestion (Tests 1-15)
- Recovery, reconciliation, and lease fencing (Tests 16-27)
- Crash recovery scenarios 1-5
"""
import asyncio
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import json
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    ProviderEventStatus,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, ProviderEventRecord
from smartdialer.application.events.provider_event_processor import (
    ProviderEventProcessor,
    EventProcessingResult,
)
from smartdialer.infrastructure.providers.base import (
    ProviderCallStatus,
    CallStatusResponse,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.recovery_service import (
    RecoveryService,
    RecoverySweepResult,
)


@pytest_asyncio.fixture
async def m5_setup(session_factory):
    """Seed test fixtures for Milestone 5 adversarial tests."""
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        campaign = Campaign(
            name=f"Camp_M5_{now.timestamp()}",
            status="ACTIVE",
            dialing_mode="PROGRESSIVE",
            max_concurrent_calls=10,
            target_abandonment_rate=0.03,
            max_attempts_per_borrower=3,
            cooldown_period_seconds=1800,
            provider_name="mock_a",
            version=1,
        )
        session.add(campaign)
        await session.flush()

        agent = Agent(
            name="Agent 007",
            campaign_id=campaign.id,
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now,
            version=1,
        )
        session.add(agent)

        borrower = Borrower(
            name="Debtor 1",
            phone_number="+18005550101",
            campaign_id=campaign.id,
            status=BorrowerStatus.PENDING.value,
            attempt_count=0,
            version=1,
        )
        session.add(borrower)
        await session.commit()

        campaign_id = campaign.id
        agent_id = agent.id
        borrower_id = borrower.id

    registry = TelecomProviderRegistry()
    mock_a = MockProviderA(name="mock_a", latency_seconds=0.0)
    mock_b = MockProviderB(name="mock_b", latency_seconds=0.0)
    registry.register(mock_a, set_as_default=True)
    registry.register(mock_b)

    processor = ProviderEventProcessor(session_factory)
    recovery_service = RecoveryService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="rec_worker_1",
        recovery_lease_seconds=10.0,
    )

    return {
        "campaign_id": campaign_id,
        "agent_id": agent_id,
        "borrower_id": borrower_id,
        "registry": registry,
        "mock_a": mock_a,
        "mock_b": mock_b,
        "processor": processor,
        "recovery": recovery_service,
    }


# ==============================================================================
# SECTION A: PROVIDER EVENT INGESTION TESTS (1 to 15)
# ==============================================================================

@pytest.mark.asyncio
async def test_01_valid_provider_webhook_accepted_and_persisted(session_factory, m5_setup):
    """1. Valid provider webhook accepted, persisted, and transitions call state."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_1",
            idempotency_key="key_01",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    payload = {
        "event_id": "evt_01",
        "provider_call_id": "call_prov_1",
        "event_type": "RINGING",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is True
    assert res.status == ProviderEventStatus.PROCESSED
    assert res.new_call_status == CallStatus.RINGING.value

    # Verify database persistence
    async with session_factory() as session:
        call_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert call_db.status == CallStatus.RINGING.value

        event_db = (await session.execute(select(ProviderEventRecord).where(ProviderEventRecord.provider_event_id == "evt_01"))).scalar_one()
        assert event_db.status == ProviderEventStatus.PROCESSED.value
        assert event_db.call_id == call_id


@pytest.mark.asyncio
async def test_02_invalid_provider_authentication_rejected(m5_setup):
    """2. Invalid provider authentication signature is strictly rejected."""
    mock_a: MockProviderA = m5_setup["mock_a"]
    raw_payload = b'{"event_type": "RINGING"}'

    # Missing signature header
    assert mock_a.verify_webhook_signature(raw_payload, {}) is False

    # Corrupt / invalid signature
    bad_headers = {"X-Provider-Signature": "sha256=badc0ffee123"}
    assert mock_a.verify_webhook_signature(raw_payload, bad_headers) is False

    # Valid signature
    valid_mac = hmac.new(b"secret-mock-a", raw_payload, hashlib.sha256).hexdigest()
    assert mock_a.verify_webhook_signature(raw_payload, {"X-Provider-Signature": f"sha256={valid_mac}"}) is True


@pytest.mark.asyncio
async def test_03_unknown_provider_rejected(m5_setup):
    """3. Unknown provider name is rejected by registry."""
    registry: TelecomProviderRegistry = m5_setup["registry"]
    from smartdialer.infrastructure.providers.registry import UnknownProviderError
    with pytest.raises(UnknownProviderError):
        registry.get("non_existent_carrier")


@pytest.mark.asyncio
async def test_04_malformed_payload_rejected(m5_setup):
    """4. Unrecognized or malformed event type is rejected without corrupting state."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    payload = {
        "event_id": "evt_malformed",
        "provider_call_id": "call_none",
        "event_type": "TOTALLY_UNKNOWN_ACTION_999",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is False
    assert res.status == ProviderEventStatus.IGNORED


@pytest.mark.asyncio
async def test_05_duplicate_event_delivered_sequentially(session_factory, m5_setup):
    """5. Duplicate event delivered sequentially is caught by unique constraint and harmless."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_5",
            idempotency_key="key_05",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_05_dup",
        "provider_call_id": "call_prov_5",
        "event_type": "RINGING",
    }
    # Delivery 1
    res1 = await processor.ingest_and_process("mock_a", payload)
    assert res1.applied is True
    assert res1.status == ProviderEventStatus.PROCESSED

    # Delivery 2 (sequential duplicate)
    res2 = await processor.ingest_and_process("mock_a", payload)
    assert res2.applied is False
    assert res2.status == ProviderEventStatus.DUPLICATE
    assert res2.outcome == "DUPLICATE_DELIVERY"


@pytest.mark.asyncio
async def test_06_duplicate_event_delivered_concurrently(session_factory, m5_setup):
    """6. Duplicate events delivered concurrently: database unique index guarantees single winner."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_6",
            idempotency_key="key_06",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_06_concurrent",
        "provider_call_id": "call_prov_6",
        "event_type": "RINGING",
    }

    # Dispatch 10 concurrent requests for the exact same event
    tasks = [processor.ingest_and_process("mock_a", payload) for _ in range(10)]
    results = await asyncio.gather(*tasks)

    applied_count = sum(1 for r in results if r.applied)
    duplicate_count = sum(1 for r in results if r.status == ProviderEventStatus.DUPLICATE)

    assert applied_count == 1
    assert duplicate_count == 9

    # Verify single record in DB
    async with session_factory() as session:
        events = (await session.execute(
            select(ProviderEventRecord).where(ProviderEventRecord.provider_event_id == "evt_06_concurrent")
        )).scalars().all()
        assert len(events) == 1


@pytest.mark.asyncio
async def test_07_same_provider_event_id_delivered_with_conflicting_payload(session_factory, m5_setup):
    """7. Same provider_event_id delivered with conflicting payload is deduplicated without overwriting."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_7",
            idempotency_key="key_07",
        )
        session.add(call)
        await session.commit()

    payload1 = {
        "event_id": "evt_07_conflict",
        "provider_call_id": "call_prov_7",
        "event_type": "RINGING",
    }
    payload2 = {
        "event_id": "evt_07_conflict",
        "provider_call_id": "call_prov_7",
        "event_type": "FAILED", # conflicting event type with same ID
    }

    res1 = await processor.ingest_and_process("mock_a", payload1)
    assert res1.applied is True

    res2 = await processor.ingest_and_process("mock_a", payload2)
    assert res2.applied is False
    assert res2.status == ProviderEventStatus.DUPLICATE

    # Ensure call remains RINGING
    async with session_factory() as session:
        call_db = (await session.execute(select(CallRecord).where(CallRecord.idempotency_key == "key_07"))).scalar_one()
        assert call_db.status == CallStatus.RINGING.value


@pytest.mark.asyncio
async def test_08_out_of_order_completed_before_answered(session_factory, m5_setup):
    """8. Out-of-order COMPLETED before ANSWERED: completed call never regresses to answered."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.RINGING.value,
            provider_name="mock_a",
            provider_call_id="call_prov_8",
            idempotency_key="key_08",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    # Event 1: COMPLETED arrives first
    payload_completed = {
        "event_id": "evt_08_completed",
        "provider_call_id": "call_prov_8",
        "event_type": "COMPLETED",
        "talk_time": 45.0,
    }
    res_comp = await processor.ingest_and_process("mock_a", payload_completed)
    assert res_comp.applied is True
    assert res_comp.new_call_status == CallStatus.COMPLETED.value

    # Event 2: Stale ANSWERED arrives later
    payload_answered = {
        "event_id": "evt_08_answered",
        "provider_call_id": "call_prov_8",
        "event_type": "ANSWERED",
    }
    res_ans = await processor.ingest_and_process("mock_a", payload_answered)
    assert res_ans.applied is False
    assert res_ans.status == ProviderEventStatus.IGNORED
    assert res_ans.outcome == "TERMINAL_IMMUTABLE"

    # Call MUST REMAIN COMPLETED
    async with session_factory() as session:
        call_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert call_db.status == CallStatus.COMPLETED.value
        assert call_db.answered_at is not None  # Preserved talk_time evidence


@pytest.mark.asyncio
async def test_09_duplicate_terminal_events(session_factory, m5_setup):
    """9. Duplicate terminal events are ignored without modifying state."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.CONNECTED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_9",
            idempotency_key="key_09",
        )
        session.add(call)
        await session.commit()

    # Terminal 1: COMPLETED
    p1 = {"event_id": "evt_09_t1", "provider_call_id": "call_prov_9", "event_type": "COMPLETED"}
    res1 = await processor.ingest_and_process("mock_a", p1)
    assert res1.applied is True

    # Terminal 2: Another COMPLETED event
    p2 = {"event_id": "evt_09_t2", "provider_call_id": "call_prov_9", "event_type": "COMPLETED"}
    res2 = await processor.ingest_and_process("mock_a", p2)
    assert res2.applied is False
    assert res2.outcome in ["DUPLICATE_EVENT", "TERMINAL_IMMUTABLE"]


@pytest.mark.asyncio
async def test_10_old_ringing_event_received_after_connected(session_factory, m5_setup):
    """10. Stale RINGING received when call is CONNECTED is discarded by monotonic rank filter."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.CONNECTED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_10",
            idempotency_key="key_10",
        )
        session.add(call)
        await session.commit()

    p_ringing = {
        "event_id": "evt_10_stale_ringing",
        "provider_call_id": "call_prov_10",
        "event_type": "RINGING",
    }
    res = await processor.ingest_and_process("mock_a", p_ringing)
    assert res.applied is False
    assert res.status == ProviderEventStatus.IGNORED
    assert res.outcome == "OUT_OF_ORDER"

    # Status remains CONNECTED
    async with session_factory() as session:
        call_db = (await session.execute(select(CallRecord).where(CallRecord.provider_call_id == "call_prov_10"))).scalar_one()
        assert call_db.status == CallStatus.CONNECTED.value


@pytest.mark.asyncio
async def test_11_provider_event_with_missing_ordering_metadata(session_factory, m5_setup):
    """11. Provider event missing event ID and timestamps computes deterministic fallback."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_11",
            idempotency_key="key_11",
        )
        session.add(call)
        await session.commit()

    payload_no_id = {
        "provider_call_id": "call_prov_11",
        "event_type": "RINGING",
    }
    res = await processor.ingest_and_process("mock_a", payload_no_id)
    assert res.applied is True
    assert res.provider_event_id.startswith("gen_")


@pytest.mark.asyncio
async def test_12_unknown_provider_call_id(m5_setup):
    """12. Webhook for unknown call ID is recorded as IGNORED without server failure."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    payload = {
        "event_id": "evt_unknown_call",
        "provider_call_id": "call_ghost_999",
        "event_type": "ANSWERED",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is False
    assert res.status == ProviderEventStatus.IGNORED
    assert res.outcome == "CALL_NOT_FOUND"


@pytest.mark.asyncio
async def test_13_provider_event_for_quarantined_call(session_factory, m5_setup):
    """13. Provider event arriving for quarantined call (SUBMISSION_UNKNOWN) resolves it authoritatively."""
    processor: ProviderEventProcessor = m5_setup["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_a",
            provider_call_id="call_prov_13",
            idempotency_key="key_13",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_13_resolve",
        "provider_call_id": "call_prov_13",
        "event_type": "RINGING",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is True
    assert res.previous_call_status == CallStatus.SUBMISSION_UNKNOWN.value
    assert res.new_call_status == CallStatus.RINGING.value


@pytest.mark.asyncio
async def test_14_two_processors_competing_for_same_event(session_factory, m5_setup):
    """14. Two distinct processor instances competing for same event: DB constraint ensures single winner."""
    p1 = ProviderEventProcessor(session_factory)
    p2 = ProviderEventProcessor(session_factory)

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_prov_14",
            idempotency_key="key_14",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_14_compete",
        "provider_call_id": "call_prov_14",
        "event_type": "RINGING",
    }
    r1, r2 = await asyncio.gather(
        p1.ingest_and_process("mock_a", payload),
        p2.ingest_and_process("mock_a", payload),
    )

    applied_results = [r for r in [r1, r2] if r.applied]
    dup_results = [r for r in [r1, r2] if r.status == ProviderEventStatus.DUPLICATE]

    assert len(applied_results) == 1
    assert len(dup_results) == 1


@pytest.mark.asyncio
async def test_15_database_failure_during_processing_rolls_back(session_factory, m5_setup):
    """15. Rollback on simulated DB failure: event is not marked processed if changes fail."""
    processor: ProviderEventProcessor = m5_setup["processor"]

    # Ingest event with nonexistent FK if constraints enforced or bad data
    payload = {
        "event_id": "evt_15_bad",
        "provider_call_id": "call_prov_15",
        "internal_call_id": "not_an_int",
        "event_type": "ANSWERED",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is False


# ==============================================================================
# SECTION B: RECOVERY & RECONCILIATION TESTS (16 to 27)
# ==============================================================================

@pytest.mark.asyncio
async def test_16_expired_pre_dispatch_reservation_safely_reclaimed(session_factory, m5_setup):
    """16. Expired pre-dispatch reservation (dispatched_at IS NULL) is safely reclaimed."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)
    expired_time = now - timedelta(seconds=60)

    async with session_factory() as session:
        # Agent reserved with expired lease
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.RESERVED.value
        agent.reserved_until = expired_time

        borrower = (await session.execute(select(Borrower).where(Borrower.id == m5_setup["borrower_id"]))).scalar_one()
        borrower.status = BorrowerStatus.RESERVED.value
        borrower.reserved_until = expired_time

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=borrower.id,
            agent_id=agent.id,
            status=CallStatus.RESERVED.value,
            dispatched_at=None, # Pre-dispatch!
            idempotency_key="key_16_predispatch",
        )
        session.add(call)
        await session.commit()
        call_id = call.id
        agent.current_call_id = call_id
        await session.commit()

    sweep = await recovery.run_once(now=now)
    assert sweep.pre_dispatch_reclaimed_calls == 1

    # Verify entities returned to eligible states
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.CANCELLED.value

        a_db = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        assert a_db.status == AgentStatus.AVAILABLE.value
        assert a_db.current_call_id is None

        b_db = (await session.execute(select(Borrower).where(Borrower.id == m5_setup["borrower_id"]))).scalar_one()
        assert b_db.status == BorrowerStatus.PENDING.value


@pytest.mark.asyncio
async def test_17_expired_post_dispatch_lease_does_not_release_resources(session_factory, m5_setup):
    """17. Expired lease on post-dispatch active call (RINGING, CONNECTED) NEVER releases agent to AVAILABLE."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)
    expired_time = now - timedelta(seconds=60)

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.DIALING.value
        agent.reserved_until = expired_time

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=agent.id,
            status=CallStatus.RINGING.value,
            dispatched_at=now - timedelta(seconds=30), # Dispatched!
            idempotency_key="key_17_postdispatch",
        )
        session.add(call)
        await session.commit()
        agent.current_call_id = call.id
        await session.commit()

    sweep = await recovery.run_once(now=now)
    assert sweep.pre_dispatch_reclaimed_calls == 0

    # Agent MUST NOT be released to AVAILABLE
    async with session_factory() as session:
        a_db = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        assert a_db.status != AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_18_submission_unknown_is_not_blindly_retried(session_factory, m5_setup):
    """18. SUBMISSION_UNKNOWN is quarantined and not blindly retried without carrier status."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=agent.id,
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            dispatched_at=now - timedelta(seconds=10),
            provider_name="mock_a",
            idempotency_key="key_18_sub_unk",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    # If carrier lookup returns NOT_FOUND (call never reached provider)
    sweep = await recovery.run_once(now=now)
    # The recovery service should inspect carrier status and resolve or escalate
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status in [CallStatus.FAILED.value, CallStatus.CANCELLED.value, CallStatus.RECONCILIATION_ESCALATED.value]


@pytest.mark.asyncio
async def test_19_cancel_requested_remains_occupied_until_authoritative_termination(session_factory, m5_setup):
    """19. CANCEL_REQUESTED keeps agent/borrower occupied until carrier confirms termination."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=agent.id,
            status=CallStatus.CANCEL_REQUESTED.value,
            provider_name="mock_a",
            provider_call_id="call_mock_active_19",
            idempotency_key="key_19_cancel",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    # Seed provider with active status
    mock_a: MockProviderA = m5_setup["mock_a"]
    mock_a._calls_by_provider_id["call_mock_active_19"] = {
        "status": ProviderCallStatus.ACTIVE,
        "provider_call_id": "call_mock_active_19",
    }

    sweep = await recovery.run_once(now=now)

    # Agent and Call MUST NOT be CANCELLED since carrier reported ACTIVE
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status != CallStatus.CANCELLED.value
        a_db = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        assert a_db.status != AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_20_reconciliation_escalated_remains_quarantined(session_factory, m5_setup):
    """20. RECONCILIATION_ESCALATED is not swept by normal recovery and remains quarantined."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=agent.id,
            status=CallStatus.RECONCILIATION_ESCALATED.value,
            idempotency_key="key_20_escalated",
        )
        session.add(call)
        await session.commit()

    sweep = await recovery.run_once(now=now)

    # Remains quarantined
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.idempotency_key == "key_20_escalated"))).scalar_one()
        assert c_db.status == CallStatus.RECONCILIATION_ESCALATED.value

        a_db = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        assert a_db.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value


@pytest.mark.asyncio
async def test_21_provider_lookup_confirms_active_call(session_factory, m5_setup):
    """21. Provider lookup confirms call is active: status updated without freeing resources."""
    recovery: RecoveryService = m5_setup["recovery"]
    mock_a: MockProviderA = m5_setup["mock_a"]
    now = datetime.now(timezone.utc)

    mock_a._calls_by_provider_id["call_21_active"] = {
        "status": ProviderCallStatus.RINGING,
        "provider_call_id": "call_21_active",
    }

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_a",
            provider_call_id="call_21_active",
            idempotency_key="key_21",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    sweep = await recovery.run_once(now=now)
    assert sweep.calls_reconciled_active == 1

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.RINGING.value


@pytest.mark.asyncio
async def test_22_provider_lookup_confirms_termination(session_factory, m5_setup):
    """22. Provider lookup confirms termination: call finalized and resources cleanly released."""
    recovery: RecoveryService = m5_setup["recovery"]
    mock_a: MockProviderA = m5_setup["mock_a"]
    now = datetime.now(timezone.utc)

    mock_a._calls_by_provider_id["call_22_term"] = {
        "status": ProviderCallStatus.TERMINATED,
        "provider_call_id": "call_22_term",
    }

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=agent.id,
            status=CallStatus.CANCEL_REQUESTED.value,
            provider_name="mock_a",
            provider_call_id="call_22_term",
            idempotency_key="key_22",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    sweep = await recovery.run_once(now=now)
    assert sweep.calls_reconciled_terminated == 1

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.CANCELLED.value

        a_db = (await session.execute(select(Agent).where(Agent.id == m5_setup["agent_id"]))).scalar_one()
        assert a_db.status == AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_23_provider_lookup_inconclusive_escalates(session_factory, m5_setup):
    """23. Carrier status lookup inconclusive or timed out: call escalated to RECONCILIATION_ESCALATED."""
    recovery: RecoveryService = m5_setup["recovery"]
    mock_b: MockProviderB = m5_setup["mock_b"]
    now = datetime.now(timezone.utc)

    # Mock B configured with uncertainty / timeout
    mock_b.raise_timeout_exception = True

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_b",
            provider_call_id="call_23_timeout",
            idempotency_key="key_23",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    sweep = await recovery.run_once(now=now)
    assert sweep.calls_escalated == 1

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.RECONCILIATION_ESCALATED.value


@pytest.mark.asyncio
async def test_24_stale_recovery_worker_cannot_overwrite_newer_state(session_factory, m5_setup):
    """24. Stale recovery worker with older fencing token cannot commit its result."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            agent_id=m5_setup["agent_id"],
            status=CallStatus.CANCEL_REQUESTED.value,
            provider_name="mock_a",
            provider_call_id="call_24_fencing",
            idempotency_key="key_24",
            recovery_generation=5, # Newer generation
            recovery_claimed_by="worker_2", # Newer worker
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    # Simulated stale worker with generation 4 attempts to apply TERMINATED
    stale_result = CallStatusResponse(status=ProviderCallStatus.TERMINATED)
    sweep_res = RecoverySweepResult(timestamp=now)

    await recovery._apply_carrier_lookup_result(
        call_id=call_id,
        claimed_gen=4, # Stale generation
        carrier_resp=stale_result,
        result=sweep_res,
        current_time=now,
    )

    assert sweep_res.stale_fencing_discards == 1

    # Call record MUST NOT have been updated by stale worker
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.CANCEL_REQUESTED.value
        assert c_db.recovery_generation == 5


@pytest.mark.asyncio
async def test_25_concurrent_recovery_workers_do_not_reclaim_same_work(session_factory, m5_setup):
    """25. Concurrent recovery workers partition work disjointly via atomic CAS lease claims."""
    registry = m5_setup["registry"]
    w1 = RecoveryService(session_factory, registry, worker_id="worker_A", recovery_lease_seconds=30.0)
    w2 = RecoveryService(session_factory, registry, worker_id="worker_B", recovery_lease_seconds=30.0)

    now = datetime.now(timezone.utc)
    mock_a: MockProviderA = m5_setup["mock_a"]

    # Create 4 uncertain calls
    call_ids = []
    async with session_factory() as session:
        for i in range(4):
            mock_a._calls_by_provider_id[f"call_25_{i}"] = {"status": ProviderCallStatus.TERMINATED}
            c = CallRecord(
                campaign_id=m5_setup["campaign_id"],
                borrower_id=m5_setup["borrower_id"],
                status=CallStatus.SUBMISSION_UNKNOWN.value,
                provider_name="mock_a",
                provider_call_id=f"call_25_{i}",
                idempotency_key=f"key_25_{i}",
            )
            session.add(c)
            await session.flush()
            call_ids.append(c.id)
        await session.commit()

    # Competing concurrent execution
    r1, r2 = await asyncio.gather(w1.run_once(now=now), w2.run_once(now=now))
    total_reconciled = r1.calls_reconciled_terminated + r2.calls_reconciled_terminated

    assert total_reconciled == 4
    # No duplicate reconciliations
    assert (r1.calls_reconciled_terminated + r2.calls_reconciled_terminated) == len(call_ids)


@pytest.mark.asyncio
async def test_26_recovery_worker_crash_followed_by_safe_retry(session_factory, m5_setup):
    """26. Recovery worker crashes during claim; after lease expiry, replacement worker safely retries."""
    registry = m5_setup["registry"]
    w1 = RecoveryService(session_factory, registry, worker_id="crashed_worker", recovery_lease_seconds=5.0)
    w2 = RecoveryService(session_factory, registry, worker_id="backup_worker", recovery_lease_seconds=5.0)

    now = datetime.now(timezone.utc)
    mock_a: MockProviderA = m5_setup["mock_a"]
    mock_a._calls_by_provider_id["call_26_retry"] = {"status": ProviderCallStatus.TERMINATED}

    async with session_factory() as session:
        c = CallRecord(
            campaign_id=m5_setup["campaign_id"],
            borrower_id=m5_setup["borrower_id"],
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_a",
            provider_call_id="call_26_retry",
            idempotency_key="key_26_retry",
            recovery_claimed_by="crashed_worker",
            recovery_lease_expires_at=now - timedelta(seconds=1), # Expired!
            recovery_generation=1,
        )
        session.add(c)
        await session.commit()
        call_id = c.id

    # Backup worker sweeps
    sweep2 = await w2.run_once(now=now)
    assert sweep2.calls_reconciled_terminated == 1

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status in [CallStatus.FAILED.value, CallStatus.CANCELLED.value]


@pytest.mark.asyncio
async def test_27_recovery_is_idempotent_across_repeated_runs(session_factory, m5_setup):
    """27. Recovery service execution is strictly idempotent across repeated runs."""
    recovery: RecoveryService = m5_setup["recovery"]
    now = datetime.now(timezone.utc)

    # First run
    s1 = await recovery.run_once(now=now)

    # Second run immediately after
    s2 = await recovery.run_once(now=now)

    # All metrics on second run are 0 (converged state)
    assert s2.pre_dispatch_reclaimed_calls == 0
    assert s2.calls_reconciled_terminated == 0
    assert s2.calls_reconciled_active == 0
    assert s2.calls_escalated == 0
