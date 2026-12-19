"""
Targeted Closure Tests for Milestone 5:
1. Completion evidence & contradictory delayed answered
2. Cryptographic timestamp binding & replay protection
3. Stale PROCESSING event recovery with atomic CAS fencing
4. Fallback identity ambiguity & conservative deduplication
"""
import json
import time
import uuid
import hmac
import hashlib
from datetime import datetime, timezone, timedelta
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CampaignStatus,
    ProviderEventStatus,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, ProviderEventRecord
from smartdialer.application.events.provider_event_processor import (
    ProviderEventProcessor,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService


# ==============================================================================
# Area 1: Completion Evidence & Contradictory Delayed ANSWERED
# ==============================================================================

@pytest.mark.asyncio
async def test_area_1_ambiguous_completion_routes_to_reconciliation(session_factory: async_sessionmaker[AsyncSession]):
    """
    Verify: A COMPLETED webhook without connection evidence or terminal reason
    on an un-answered call routes to RECONCILIATION_REQUIRED, NOT fabricating COMPLETED.
    """
    now = datetime.now(timezone.utc)
    provider_call_id = f"prov_ambig_{uuid.uuid4().hex[:8]}"

    async with session_factory() as session:
        campaign = Campaign(
            name=f"Camp_{now.timestamp()}",
            status=CampaignStatus.ACTIVE.value,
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
            name="Agent 1",
            campaign_id=campaign.id,
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now,
            version=1,
        )
        session.add(agent)
        await session.flush()

        borrower = Borrower(
            name="Borrower 1",
            campaign_id=campaign.id,
            phone_number="+15551112222",
            status=BorrowerStatus.DIALING.value,
            attempt_count=1,
            version=1,
        )
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            agent_id=agent.id,
            provider_name="mock_a",
            provider_call_id=provider_call_id,
            idempotency_key=str(uuid.uuid4()),
            status=CallStatus.RINGING.value,
            dispatched_at=now,
            version=1,
        )
        session.add(call)
        await session.flush()

        agent.current_call_id = call.id
        borrower.current_call_id = call.id

        event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id=f"evt_{uuid.uuid4().hex[:8]}",
            provider_call_id=provider_call_id,
            call_id=call.id,
            event_type="COMPLETED",
            payload=json.dumps({"call_id": provider_call_id, "event": "COMPLETED"}),  # No talk_time, no reason
            status=ProviderEventStatus.PENDING.value,
            received_at=now,
        )
        session.add(event)
        await session.commit()

        call_id = call.id
        agent_id = agent.id
        borrower_id = borrower.id

    processor = ProviderEventProcessor(session_factory)
    results = await processor.process_all_pending_events()
    assert len(results) == 1

    async with session_factory() as session:
        c = await session.get(CallRecord, call_id)
        assert c.status == CallStatus.RECONCILIATION_REQUIRED.value
        a = await session.get(Agent, agent_id)
        assert a.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        b = await session.get(Borrower, borrower_id)
        assert b.status == BorrowerStatus.UNDER_RECONCILIATION.value


@pytest.mark.asyncio
async def test_area_1_delayed_answered_contradicting_ambiguous_escalates(session_factory: async_sessionmaker[AsyncSession]):
    """
    Verify: A delayed ANSWERED event containing positive connection evidence
    contradicts an earlier ambiguous completion and escalates to RECONCILIATION_ESCALATED.
    """
    now = datetime.now(timezone.utc)
    provider_call_id = f"prov_esc_{uuid.uuid4().hex[:8]}"

    async with session_factory() as session:
        campaign = Campaign(
            name=f"Camp_{now.timestamp()}",
            status=CampaignStatus.ACTIVE.value,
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
            name="Agent 1",
            campaign_id=campaign.id,
            status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
            last_heartbeat_at=now,
            version=1,
        )
        session.add(agent)
        await session.flush()

        borrower = Borrower(
            name="Borrower 1",
            campaign_id=campaign.id,
            phone_number="+15551112222",
            status=BorrowerStatus.UNDER_RECONCILIATION.value,
            attempt_count=1,
            version=1,
        )
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            agent_id=agent.id,
            provider_name="mock_a",
            provider_call_id=provider_call_id,
            idempotency_key=str(uuid.uuid4()),
            status=CallStatus.RECONCILIATION_REQUIRED.value,
            dispatched_at=now,
            version=1,
        )
        session.add(call)
        await session.flush()

        agent.current_call_id = call.id
        borrower.current_call_id = call.id

        event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id=f"evt_{uuid.uuid4().hex[:8]}",
            provider_call_id=provider_call_id,
            call_id=call.id,
            event_type="ANSWERED",
            payload=json.dumps({"call_id": provider_call_id, "event": "ANSWERED", "answered_at": now.isoformat()}),
            status=ProviderEventStatus.PENDING.value,
            received_at=now,
        )
        session.add(event)
        await session.commit()

        call_id = call.id

    processor = ProviderEventProcessor(session_factory)
    results = await processor.process_all_pending_events()
    assert len(results) == 1

    async with session_factory() as session:
        c = await session.get(CallRecord, call_id)
        assert c.status == CallStatus.RECONCILIATION_ESCALATED.value


# ==============================================================================
# Area 2: Cryptographic Timestamp Binding & Replay Protection
# ==============================================================================

def test_area_2_cryptographic_timestamp_binding():
    """
    Verify: Modifying timestamp invalidates the signature.
    Expired timestamps are rejected (>300s).
    Signature cannot be replayed with modified timestamp.
    """
    provider = MockProviderA(name="mock_a", webhook_secret="super_secret_test_key_123")
    payload = b'{"event":"RINGING","call_id":"call_123"}'
    now_ts = time.time()
    valid_sig, valid_headers = provider.create_signature(payload, timestamp=now_ts)
    assert provider.verify_webhook_signature(payload, valid_headers) is True

    # 1. Modifying timestamp header invalidates signature
    tampered_headers = dict(valid_headers)
    tampered_headers["X-Provider-Timestamp"] = str(int(now_ts) + 10)
    assert provider.verify_webhook_signature(payload, tampered_headers) is False

    # 2. Modifying payload with valid timestamp header and signature fails
    tampered_payload = b'{"event":"ANSWERED","call_id":"call_123"}'
    assert provider.verify_webhook_signature(tampered_payload, valid_headers) is False

    # 3. Expired timestamp (>300s) fails even if signature is cryptographically valid
    expired_ts = now_ts - 305
    expired_sig, expired_headers = provider.create_signature(payload, timestamp=expired_ts)
    assert provider.verify_webhook_signature(payload, expired_headers) is False

    # 4. Replay attack: Attacker tries to update timestamp to current time while keeping old signature
    replayed_headers = dict(expired_headers)
    replayed_headers["X-Provider-Timestamp"] = str(int(time.time()))
    assert provider.verify_webhook_signature(payload, replayed_headers) is False


# ==============================================================================
# Area 3: Stale PROCESSING Event Recovery with Atomic CAS Fencing
# ==============================================================================

@pytest.mark.asyncio
async def test_area_3_stale_processing_recovery_seven_step_sequence(session_factory: async_sessionmaker[AsyncSession]):
    """
    Test exact 7-step failure:
    1. Worker A claims event (PENDING -> PROCESSING, claim_generation=1).
    2. Claim is committed.
    3. Worker A crashes before processing completes.
    4. Event remains PROCESSING.
    5. Recovery runs after lease expires.
    6. Worker B safely reclaims and processes event (claim_generation=2).
    7. Worker A cannot later overwrite Worker B's result (CAS fence rejects gen 1).
    """
    now_t0 = datetime.now(timezone.utc)
    provider_call_id = f"prov_fence_{uuid.uuid4().hex[:8]}"

    # Setup call and event
    async with session_factory() as session:
        campaign = Campaign(
            name=f"Camp_{now_t0.timestamp()}",
            status=CampaignStatus.ACTIVE.value,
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
            name="Agent 1",
            campaign_id=campaign.id,
            status=AgentStatus.DIALING.value,
            last_heartbeat_at=now_t0,
            version=1,
        )
        session.add(agent)
        await session.flush()

        borrower = Borrower(
            name="Borrower 1",
            campaign_id=campaign.id,
            phone_number="+15551112222",
            status=BorrowerStatus.DIALING.value,
            attempt_count=1,
            version=1,
        )
        session.add(borrower)
        await session.flush()

        call = CallRecord(
            campaign_id=campaign.id,
            borrower_id=borrower.id,
            agent_id=agent.id,
            provider_name="mock_a",
            provider_call_id=provider_call_id,
            idempotency_key=str(uuid.uuid4()),
            status=CallStatus.INITIATED.value,
            dispatched_at=now_t0,
            version=1,
        )
        session.add(call)
        await session.flush()

        event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id=f"evt_{uuid.uuid4().hex[:8]}",
            provider_call_id=provider_call_id,
            call_id=call.id,
            event_type="RINGING",
            payload=json.dumps({"call_id": provider_call_id, "event": "RINGING"}),
            status=ProviderEventStatus.PENDING.value,
            received_at=now_t0,
        )
        session.add(event)
        await session.commit()

        call_id = call.id
        event_id = event.id

    # Step 1 & 2: Worker A claims event
    worker_a = "worker_a_pid_1001"
    async with session_factory() as session:
        await session.execute(
            update(ProviderEventRecord)
            .where(ProviderEventRecord.id == event_id)
            .values(
                status="PROCESSING",
                locked_by=worker_a,
                locked_until=now_t0 + timedelta(seconds=2),
                claim_generation=1,
            )
        )
        await session.commit()

    # Step 3 & 4: Worker A crashes; event remains in PROCESSING
    async with session_factory() as session:
        e = await session.get(ProviderEventRecord, event_id)
        assert e.status == "PROCESSING"
        assert e.claim_generation == 1
        assert e.locked_by == worker_a

    # Step 5 & 6: Recovery runs after lease expires. Worker B reclaims and processes event
    now_t1 = now_t0 + timedelta(seconds=5)  # Lease expired
    worker_b = "worker_b_pid_2002"
    processor_b = ProviderEventProcessor(session_factory)
    
    results_b = await processor_b.process_all_pending_events(worker_id=worker_b, lease_seconds=10.0, now=now_t1)
    assert len(results_b) == 1
    assert results_b[0].applied is True

    async with session_factory() as session:
        e = await session.get(ProviderEventRecord, event_id)
        assert e.status == ProviderEventStatus.PROCESSED.value
        assert e.claim_generation == 2
        assert e.locked_by is None
        assert e.locked_until is None
        
        c = await session.get(CallRecord, call_id)
        assert c.status == CallStatus.RINGING.value

    # Step 7: Worker A wakes up and attempts to commit using stale generation 1
    processor_a = ProviderEventProcessor(session_factory)
    async with session_factory() as session:
        ev_stale = await session.get(ProviderEventRecord, event_id)
        res_a = await processor_a._process_event_in_session(
            session=session,
            event_record=ev_stale,
            provider_name=ev_stale.provider_name,
            stable_event_id=ev_stale.provider_event_id,
            provider_call_id=ev_stale.provider_call_id,
            internal_call_id_hint=ev_stale.call_id,
            raw_event_type=ev_stale.event_type,
            payload=json.loads(ev_stale.payload),
            current_time=now_t1 + timedelta(seconds=1),
            expected_generation=1,     # Stale generation!
            expected_worker_id=worker_a,
        )
        assert res_a.outcome == "STALE_PROCESSING_CLAIM_DISCARDED"
        assert res_a.applied is False, "Worker A's stale commit MUST be rejected by CAS fence"


# ==============================================================================
# Area 4: Fallback Identity Ambiguity & Conservative Deduplication
# ==============================================================================

def test_area_4_fallback_identity_distinct_payloads_do_not_collapse():
    """
    Verify: Missing event_id, sequence, and timestamp does NOT collapse
    two distinct payloads into the same identity.
    """
    payload_1 = json.dumps({"call_id": "c1", "status": "ringing", "notes": "attempt 1"})
    payload_2 = json.dumps({"call_id": "c1", "status": "ringing", "notes": "attempt 2"})

    id_1 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="c1",
        event_type="RINGING",
        raw_payload_str=payload_1,
    )
    id_2 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="c1",
        event_type="RINGING",
        raw_payload_str=payload_2,
    )

    assert id_1 != id_2, "Distinct payloads without seq/ts must NOT collapse to identical ID"


def test_area_4_fallback_identity_identical_payloads_deduplicate():
    """
    Verify: Truly identical payloads generate identical fallback IDs
    to allow database-enforced deduplication.
    """
    payload = json.dumps({"call_id": "c1", "status": "ringing"})

    id_1 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="c1",
        event_type="RINGING",
        raw_payload_str=payload,
    )
    id_2 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="c1",
        event_type="RINGING",
        raw_payload_str=payload,
    )

    assert id_1 == id_2
    assert id_1.startswith("gen_")
