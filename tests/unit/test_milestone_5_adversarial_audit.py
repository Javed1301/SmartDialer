"""
Milestone 5 Final Adversarial Audit Test Suite.

Covers the six mission-critical audit areas:
1. Out-of-order COMPLETED event semantics
2. Webhook signature verification and replay protection
3. Provider event fallback identity and payload conflict handling
4. Recovery fencing and concurrency (exact 6-step Worker A / Worker B race)
5. API state-transition safety (occupancy protection, quarantine lockdown)
6. Pending event processing, poisoned event quarantine, and crash recovery
"""
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import json
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.api.app import create_app
from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    CampaignStatus,
    ProviderEventStatus,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, ProviderEventRecord
from smartdialer.domain.state_machines.call_fsm import CallStateMachine
from smartdialer.application.events.provider_event_processor import (
    ProviderEventProcessor,
    EventProcessingResult,
)
from smartdialer.infrastructure.providers.base import (
    CallStatusResponse,
    ProviderCallStatus,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.recovery_service import (
    RecoveryService,
    RecoverySweepResult,
)


@pytest_asyncio.fixture
async def audit_env(session_factory):
    """Seed test fixtures for adversarial audit."""
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        campaign = Campaign(
            name=f"Camp_Audit_{now.timestamp()}",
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
            name="Audit Agent",
            campaign_id=campaign.id,
            status=AgentStatus.AVAILABLE.value,
            last_heartbeat_at=now,
            version=1,
        )
        session.add(agent)

        borrower = Borrower(
            name="Audit Borrower",
            campaign_id=campaign.id,
            phone_number="+15550009999",
            status=BorrowerStatus.PENDING.value,
            attempt_count=0,
            version=1,
        )
        session.add(borrower)
        await session.commit()

        campaign_id = campaign.id
        agent_id = agent.id
        borrower_id = borrower.id

    mock_a = MockProviderA(name="mock_a", webhook_secret="secret-mock-a-123")
    mock_b = MockProviderB(name="mock_b", webhook_secret="secret-mock-b-456")
    registry = TelecomProviderRegistry()
    registry.register(mock_a, set_as_default=True)
    registry.register(mock_b)

    processor = ProviderEventProcessor(session_factory)
    recovery_service = RecoveryService(
        session_factory=session_factory,
        provider_registry=registry,
        event_processor=processor,
        worker_id="worker_audit_primary",
        recovery_lease_seconds=5.0,
    )

    from smartdialer.api.dependencies import set_container, AppContainer
    container = AppContainer()
    container.session_factory = session_factory
    container.provider_registry = registry
    container.mock_a = mock_a
    container.mock_b = mock_b
    container.event_processor = processor
    container.recovery_service = recovery_service
    set_container(container)

    app = create_app()

    return {
        "campaign_id": campaign_id,
        "agent_id": agent_id,
        "borrower_id": borrower_id,
        "mock_a": mock_a,
        "mock_b": mock_b,
        "registry": registry,
        "processor": processor,
        "recovery": recovery_service,
        "app": app,
    }


# ==============================================================================
# AREA 1: Out-of-order COMPLETED event semantics
# ==============================================================================

@pytest.mark.asyncio
async def test_area1_01_ringing_to_completed_without_answered_marks_failed(session_factory, audit_env):
    """
    1. RINGING -> COMPLETED without ANSWERED:
    When a call terminates before connection without positive talk time,
    it MUST be classified as FAILED (not COMPLETED), preventing false collection success.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.RINGING.value,
            provider_name="mock_a",
            provider_call_id="call_a1_01",
            idempotency_key="key_a1_01",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    payload = {
        "event_id": "evt_a1_01",
        "provider_call_id": "call_a1_01",
        "event_type": "COMPLETED",
        "talk_time": 0,
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is True

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.FAILED.value
        assert c_db.failure_reason in {"CALL_TERMINATED_BEFORE_CONNECTION", "AMBIGUOUS_COMPLETION_WITHOUT_ANSWER"}

        b_db = (await session.execute(select(Borrower).where(Borrower.id == audit_env["borrower_id"]))).scalar_one()
        # Borrower remains PENDING (attempt exhausted/retriable), NOT falsely COMPLETED
        assert b_db.status == BorrowerStatus.PENDING.value

        a_db = (await session.execute(select(Agent).where(Agent.id == audit_env["agent_id"]))).scalar_one()
        assert a_db.status == AgentStatus.AVAILABLE.value


@pytest.mark.asyncio
async def test_area1_02_initiated_to_completed_without_ringing_or_answered(session_factory, audit_env):
    """
    2. INITIATED -> COMPLETED without RINGING or ANSWERED:
    Direct drop from INITIATED without duration is treated as FAILED.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_a1_02",
            idempotency_key="key_a1_02",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    payload = {
        "event_id": "evt_a1_02",
        "provider_call_id": "call_a1_02",
        "event_type": "COMPLETED",
        "duration": 0,
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is True

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.FAILED.value


@pytest.mark.asyncio
async def test_area1_03_answered_to_completed_preserves_talk_time(session_factory, audit_env):
    """
    3. ANSWERED -> COMPLETED:
    Successfully connected conversation preserves talk duration and sets borrower to COMPLETED.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.ANSWERED.value,
            provider_name="mock_a",
            provider_call_id="call_a1_03",
            idempotency_key="key_a1_03",
            answered_at=now - timedelta(seconds=125),
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    payload = {
        "event_id": "evt_a1_03",
        "provider_call_id": "call_a1_03",
        "event_type": "COMPLETED",
        "talk_time": 125.0,
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is True

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.COMPLETED.value
        assert c_db.completed_at is not None
        assert c_db.answered_at is not None
        talk_duration = (c_db.completed_at - c_db.answered_at).total_seconds()
        assert talk_duration >= 0

        b_db = (await session.execute(select(Borrower).where(Borrower.id == audit_env["borrower_id"]))).scalar_one()
        assert b_db.status == BorrowerStatus.COMPLETED.value


@pytest.mark.asyncio
async def test_area1_04_completed_to_answered_regression_rejected(session_factory, audit_env):
    """
    4. COMPLETED -> ANSWERED:
    A delayed ANSWERED event arriving after call completion MUST NOT regress call state.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.COMPLETED.value,
            provider_name="mock_a",
            provider_call_id="call_a1_04",
            idempotency_key="key_a1_04",
            completed_at=datetime.now(timezone.utc),
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    # Delayed ANSWERED webhook arrives
    payload = {
        "event_id": "evt_a1_04_delayed",
        "provider_call_id": "call_a1_04",
        "event_type": "ANSWERED",
    }
    res = await processor.ingest_and_process("mock_a", payload)
    assert res.applied is False
    assert res.outcome in {"TERMINAL_IMMUTABLE", "STALE_EVENT_REGRESSION"}

    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.COMPLETED.value


@pytest.mark.asyncio
async def test_area1_05_duplicate_completed_does_not_release_agent_twice(session_factory, audit_env):
    """
    5. Duplicate COMPLETED:
    Repeated terminal deliveries must be marked DUPLICATE and must not trigger multiple releases.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.ANSWERED.value,
            provider_name="mock_a",
            provider_call_id="call_a1_05",
            idempotency_key="key_a1_05",
        )
        session.add(call)
        await session.commit()

    payload = {
        "event_id": "evt_a1_05",
        "provider_call_id": "call_a1_05",
        "event_type": "COMPLETED",
        "talk_time": 45.0,
    }
    res1 = await processor.ingest_and_process("mock_a", payload)
    assert res1.applied is True

    res2 = await processor.ingest_and_process("mock_a", payload)
    assert res2.applied is False
    assert res2.status == ProviderEventStatus.DUPLICATE


@pytest.mark.asyncio
async def test_area1_06_conflicting_completion_events_flagged_as_conflict(session_factory, audit_env):
    """
    6. Conflicting completion events:
    Same event_id arriving with conflicting semantics (e.g. COMPLETED vs FAILED) is detected.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_a1_06",
            idempotency_key="key_a1_06",
        )
        session.add(call)
        await session.commit()

    payload1 = {
        "event_id": "evt_a1_06",
        "provider_call_id": "call_a1_06",
        "event_type": "RINGING",
    }
    payload2 = {
        "event_id": "evt_a1_06",
        "provider_call_id": "call_a1_06",
        "event_type": "FAILED",
    }
    res1 = await processor.ingest_and_process("mock_a", payload1)
    assert res1.applied is True

    res2 = await processor.ingest_and_process("mock_a", payload2)
    assert res2.applied is False
    assert res2.outcome == "PAYLOAD_CONFLICT"


# ==============================================================================
# AREA 2: Webhook signature verification and replay protection
# ==============================================================================

@pytest.mark.asyncio
async def test_area2_01_tampered_request_body_rejected(audit_env):
    """1. Tampered body: altering a signed payload causes HMAC failure and returns HTTP 401."""
    app = audit_env["app"]
    secret = "secret-mock-a-123"

    original_body = json.dumps({"event_id": "evt_sec_1", "event_type": "RINGING"}).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), original_body, hashlib.sha256).hexdigest()

    tampered_body = json.dumps({"event_id": "evt_sec_1", "event_type": "COMPLETED"}).encode("utf-8")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/providers/mock_a/events",
            content=tampered_body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": sig,
            },
        )
        assert resp.status_code == 401
        assert "Invalid or missing provider authentication signature" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_area2_02_invalid_signature_rejected(audit_env):
    """2. Invalid signature: wrong secret or bogus signature returns HTTP 401."""
    app = audit_env["app"]
    body = json.dumps({"event_id": "evt_sec_2", "event_type": "RINGING"}).encode("utf-8")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/providers/mock_a/events",
            content=body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": "bogus-signature-hex",
            },
        )
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_area2_03_cross_provider_signature_rejected(audit_env):
    """3. Cross-provider signature: valid mock_b signature sent to mock_a endpoint returns HTTP 401."""
    app = audit_env["app"]
    body = json.dumps({"event_id": "evt_sec_3", "event_type": "RINGING"}).encode("utf-8")

    # Generate valid signature for mock_b
    sig_b = hmac.new(b"secret-mock-b-456", body, hashlib.sha256).hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Submit to mock_a
        resp = await client.post(
            "/api/providers/mock_a/events",
            content=body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": sig_b,
            },
        )
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_area2_04_expired_timestamp_replay_rejected(audit_env):
    """4. Expired timestamp: webhook timestamp older than 300s window is rejected as replay."""
    app = audit_env["app"]
    secret = "secret-mock-a-123"
    expired_ts = str(int(datetime.now(timezone.utc).timestamp() - 600))  # 10 minutes ago

    body = json.dumps({"event_id": "evt_sec_4", "event_type": "RINGING"}).encode("utf-8")
    canonical_expired = f"{expired_ts}.".encode("utf-8") + body
    sig = hmac.new(secret.encode("utf-8"), canonical_expired, hashlib.sha256).hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/providers/mock_a/events",
            content=body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": sig,
                "x-provider-timestamp": expired_ts,
            },
        )
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_area2_05_replayed_valid_request_is_harmlessly_deduplicated(session_factory, audit_env):
    """5. Replayed valid request: second delivery passes auth but is deduplicated harmlessly in DB."""
    app = audit_env["app"]
    secret = "secret-mock-a-123"
    current_ts = str(int(datetime.now(timezone.utc).timestamp()))

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_sec_5",
            idempotency_key="key_sec_5",
        )
        session.add(call)
        await session.commit()

    body = json.dumps({
        "event_id": "evt_sec_5",
        "provider_call_id": "call_sec_5",
        "event_type": "RINGING",
    }).encode("utf-8")
    canonical = f"{current_ts}.".encode("utf-8") + body
    sig = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # First delivery: accepted and processed
        r1 = await client.post(
            "/api/providers/mock_a/events",
            content=body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": sig,
                "x-provider-timestamp": current_ts,
            },
        )
        assert r1.status_code == 200
        assert r1.json()["applied"] is True

        # Second delivery (replay): accepted by auth, but deduplicated idempotently
        r2 = await client.post(
            "/api/providers/mock_a/events",
            content=body,
            headers={
                "content-type": "application/json",
                "x-provider-signature": sig,
                "x-provider-timestamp": current_ts,
            },
        )
        assert r2.status_code == 200
        assert r2.json()["applied"] is False
        assert r2.json()["status"] == "DUPLICATE"


# ==============================================================================
# AREA 3: Provider event fallback identity
# ==============================================================================

@pytest.mark.asyncio
async def test_area3_01_fallback_identity_determinism_and_precision_invariance(session_factory, audit_env):
    """
    1 & 2. Fallback identity is deterministic and invariant to timestamp representation.
    """
    processor: ProviderEventProcessor = audit_env["processor"]

    ts1 = datetime.fromtimestamp(1700000000.0, tz=timezone.utc)
    ts2 = datetime.fromtimestamp(1700000000.456, tz=timezone.utc)
    id1 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="call_fb_01",
        event_type="RINGING",
        provider_timestamp=ts1,
    )
    id2 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="call_fb_01",
        event_type="RINGING",
        provider_timestamp=ts2,
    )
    assert id1 == id2
    assert id1.startswith("gen_")


@pytest.mark.asyncio
async def test_area3_02_distinct_events_are_not_collapsed(session_factory, audit_env):
    """
    3. Distinct events (different sequence or event type) produce different fallback identities.
    """
    id1 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="call_fb_02",
        event_type="RINGING",
        sequence_number=1,
    )
    id2 = ProviderEventProcessor.compute_event_identity(
        provider_name="mock_a",
        provider_call_id="call_fb_02",
        event_type="ANSWERED",
        sequence_number=2,
    )
    assert id1 != id2


# ==============================================================================
# AREA 4: Recovery fencing and concurrency (Exact 6-Step Sequence)
# ==============================================================================

@pytest.mark.asyncio
async def test_area4_exact_six_step_recovery_fencing_race(session_factory, audit_env):
    """
    Strict 6-step fencing verification:
    1. Worker A claims recovery generation N.
    2. Worker A pauses (simulated slow network / GC pause).
    3. Its claim expires.
    4. Worker B claims generation N+1.
    5. Worker B completes reconciliation.
    6. Worker A resumes and attempts to persist its stale result.
    Result: Worker A MUST be rejected by database-level fencing token (stale_fencing_discards increments).
    """
    registry: TelecomProviderRegistry = audit_env["registry"]
    mock_a: MockProviderA = audit_env["mock_a"]
    now = datetime.now(timezone.utc)

    # Prepare call in UNCERTAIN status
    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.SUBMISSION_UNKNOWN.value,
            provider_name="mock_a",
            provider_call_id="call_fence_01",
            idempotency_key="key_fence_01",
        )
        session.add(call)
        await session.commit()
        call_id = call.id

    worker_a = RecoveryService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_A",
        recovery_lease_seconds=2.0,
    )
    worker_b = RecoveryService(
        session_factory=session_factory,
        provider_registry=registry,
        worker_id="worker_B",
        recovery_lease_seconds=10.0,
    )

    # 1. Worker A claims recovery generation N
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        gen_a = (c_db.recovery_generation or 0) + 1
        c_db.recovery_generation = gen_a
        c_db.recovery_claimed_by = "worker_A"
        c_db.recovery_lease_expires_at = now + timedelta(seconds=2.0)
        await session.commit()

    # 2. Worker A prepares its result but pauses before writing
    stale_carrier_resp_a = CallStatusResponse(
        status=ProviderCallStatus.TERMINATED,
        provider_call_id="call_fence_01",
    )
    res_a = RecoverySweepResult(timestamp=now)

    # 3. Time passes: Worker A's claim expires
    time_advanced = now + timedelta(seconds=5.0)

    # 4. Worker B claims generation N+1
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        lease_expires = (
            c_db.recovery_lease_expires_at
            if c_db.recovery_lease_expires_at.tzinfo
            else c_db.recovery_lease_expires_at.replace(tzinfo=timezone.utc)
        )
        assert lease_expires < time_advanced
        gen_b = c_db.recovery_generation + 1
        c_db.recovery_generation = gen_b
        c_db.recovery_claimed_by = "worker_B"
        c_db.recovery_lease_expires_at = time_advanced + timedelta(seconds=10.0)
        await session.commit()

    # 5. Worker B completes reconciliation (active call found)
    carrier_resp_b = CallStatusResponse(
        status=ProviderCallStatus.RINGING,
        provider_call_id="call_fence_01",
    )
    res_b = RecoverySweepResult(timestamp=time_advanced)
    await worker_b._apply_carrier_lookup_result(
        call_id=call_id,
        claimed_gen=gen_b,
        carrier_resp=carrier_resp_b,
        result=res_b,
        current_time=time_advanced,
    )
    assert res_b.calls_reconciled_active == 1

    # Verify Worker B persisted RINGING
    async with session_factory() as session:
        c_after_b = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_after_b.status == CallStatus.RINGING.value

    # 6. Worker A resumes and attempts to persist its stale result with generation N
    await worker_a._apply_carrier_lookup_result(
        call_id=call_id,
        claimed_gen=gen_a,
        carrier_resp=stale_carrier_resp_a,
        result=res_a,
        current_time=time_advanced + timedelta(seconds=1.0),
    )

    # Assertions: Worker A was safely discarded by fencing
    assert res_a.stale_fencing_discards == 1
    assert res_a.calls_reconciled_terminated == 0

    # In DB, Worker B's authoritative state (RINGING) was completely preserved
    async with session_factory() as session:
        c_final = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_final.status == CallStatus.RINGING.value
        assert c_final.recovery_generation == gen_b


# ==============================================================================
# AREA 5: API state-transition safety
# ==============================================================================

@pytest.mark.asyncio
async def test_area5_01_cannot_arbitrarily_set_internal_lifecycle_states(audit_env):
    """1. Clients cannot set internal lifecycle states (e.g. CONNECTED, RESERVED) via API."""
    from smartdialer.core.config import get_settings
    from smartdialer.core.security import UserRole, create_access_token
    app = audit_env["app"]
    agent_id = audit_env["agent_id"]
    token = create_access_token("audit-admin", UserRole.ADMIN, get_settings().jwt_secret)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {token}"}) as client:
        resp = await client.post(
            f"/api/agents/{agent_id}/status",
            json={"status": "CONNECTED"},
        )
        assert resp.status_code == 400
        assert "Cannot manually set internal lifecycle state" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_area5_02_cannot_make_agent_available_while_occupied_by_active_call(session_factory, audit_env):
    """2. Clients cannot make an agent AVAILABLE while an active call occupies that agent."""
    app = audit_env["app"]
    agent_id = audit_env["agent_id"]

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=agent_id,
            status=CallStatus.CONNECTED.value,
            provider_name="mock_a",
            provider_call_id="call_active_agent",
            idempotency_key="key_active_agent",
        )
        session.add(call)
        await session.flush()

        agent = (await session.execute(select(Agent).where(Agent.id == agent_id))).scalar_one()
        agent.status = AgentStatus.CONNECTED.value
        agent.current_call_id = call.id
        await session.commit()

    from smartdialer.core.config import get_settings
    from smartdialer.core.security import UserRole, create_access_token
    token = create_access_token("audit-admin", UserRole.ADMIN, get_settings().jwt_secret)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {token}"}) as client:
        resp = await client.post(
            f"/api/agents/{agent_id}/status",
            json={"status": "AVAILABLE"},
        )
        assert resp.status_code == 409
        assert "currently occupied by active call" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_area5_03_cannot_clear_agent_occupancy_unknown_via_client_api(session_factory, audit_env):
    """3. Clients cannot clear AGENT_OCCUPANCY_UNKNOWN via ordinary API status updates."""
    app = audit_env["app"]
    agent_id = audit_env["agent_id"]

    async with session_factory() as session:
        agent = (await session.execute(select(Agent).where(Agent.id == agent_id))).scalar_one()
        agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
        await session.commit()

    from smartdialer.core.config import get_settings
    from smartdialer.core.security import UserRole, create_access_token
    token = create_access_token("audit-admin", UserRole.ADMIN, get_settings().jwt_secret)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {token}"}) as client:
        resp = await client.post(
            f"/api/agents/{agent_id}/status",
            json={"status": "AVAILABLE"},
        )
        assert resp.status_code == 409
        assert "AGENT_OCCUPANCY_UNKNOWN and requires authoritative recovery" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_area5_04_heartbeat_preserves_lifecycle_state(audit_env):
    """4. Heartbeat updates do not silently alter agent lifecycle status."""
    from smartdialer.core.config import get_settings
    from smartdialer.core.security import UserRole, create_access_token
    app = audit_env["app"]
    agent_id = audit_env["agent_id"]
    token = create_access_token("audit-admin", UserRole.ADMIN, get_settings().jwt_secret)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {token}"}) as client:
        resp = await client.post(f"/api/agents/{agent_id}/heartbeat")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "AVAILABLE"
        assert data["last_heartbeat_at"] is not None


# ==============================================================================
# AREA 6: Pending event processing and crash recovery
# ==============================================================================

@pytest.mark.asyncio
async def test_area6_01_crashed_worker_pending_event_swept_and_applied(session_factory, audit_env):
    """
    1. Pending event crash recovery:
    Server crashes after inserting event into DB (status=PENDING).
    Recovery sweep finds pending event, claims it, and processes transition monotonically.
    """
    recovery: RecoveryService = audit_env["recovery"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_crash_01",
            idempotency_key="key_crash_01",
        )
        session.add(call)
        await session.flush()

        # Simulate webhook persisted in DB right before server process crashed
        event_payload = {
            "provider_call_id": "call_crash_01",
            "event_type": "RINGING",
            "timestamp": now.isoformat(),
        }
        pending_event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id="evt_crash_01",
            provider_call_id="call_crash_01",
            call_id=call.id,
            event_type="RINGING",
            payload=json.dumps(event_payload),
            status=ProviderEventStatus.PENDING.value,
            received_at=now,
        )
        session.add(pending_event)
        await session.commit()
        call_id = call.id
        event_id = pending_event.id

    # Recovery daemon executes sweep
    sweep_res = await recovery.run_once(now=now)
    assert sweep_res.pending_events_processed >= 1

    # Call transitioned to RINGING, event record marked PROCESSED
    async with session_factory() as session:
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.RINGING.value

        ev_db = (await session.execute(select(ProviderEventRecord).where(ProviderEventRecord.id == event_id))).scalar_one()
        assert ev_db.status == ProviderEventStatus.PROCESSED.value


@pytest.mark.asyncio
async def test_area6_02_poisoned_event_quarantined_does_not_block_sweep(session_factory, audit_env):
    """
    2. Poisoned / unparseable event handling:
    An unparseable event in PENDING is quarantined in FAILED without blocking valid events.
    """
    processor: ProviderEventProcessor = audit_env["processor"]
    now = datetime.now(timezone.utc)

    async with session_factory() as session:
        call = CallRecord(
            campaign_id=audit_env["campaign_id"],
            borrower_id=audit_env["borrower_id"],
            agent_id=audit_env["agent_id"],
            status=CallStatus.INITIATED.value,
            provider_name="mock_a",
            provider_call_id="call_valid_after_poison",
            idempotency_key="key_valid_after_poison",
        )
        session.add(call)
        await session.flush()

        # Poisoned event: malformed JSON payload and bad structure
        poison_event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id="evt_poison_01",
            provider_call_id="nonexistent",
            call_id=None,
            event_type="CORRUPT_TYPE",
            payload="{this is not valid json}",
            status=ProviderEventStatus.PENDING.value,
            received_at=now,
        )
        session.add(poison_event)

        # Valid subsequent event
        valid_event = ProviderEventRecord(
            provider_name="mock_a",
            provider_event_id="evt_valid_02",
            provider_call_id="call_valid_after_poison",
            call_id=call.id,
            event_type="RINGING",
            payload=json.dumps({"provider_call_id": "call_valid_after_poison", "event_type": "RINGING"}),
            status=ProviderEventStatus.PENDING.value,
            received_at=now,
        )
        session.add(valid_event)
        await session.commit()
        call_id = call.id
        poison_id = poison_event.id
        valid_id = valid_event.id

    # Sweep all pending
    results = await processor.process_all_pending_events(batch_size=10, now=now)
    assert len(results) == 2

    async with session_factory() as session:
        # Poisoned event is safely quarantined in IGNORED or FAILED
        p_db = (await session.execute(select(ProviderEventRecord).where(ProviderEventRecord.id == poison_id))).scalar_one()
        assert p_db.status in {ProviderEventStatus.FAILED.value, ProviderEventStatus.IGNORED.value}

        # Valid event succeeded
        v_db = (await session.execute(select(ProviderEventRecord).where(ProviderEventRecord.id == valid_id))).scalar_one()
        assert v_db.status == ProviderEventStatus.PROCESSED.value

        # Call transitioned to RINGING
        c_db = (await session.execute(select(CallRecord).where(CallRecord.id == call_id))).scalar_one()
        assert c_db.status == CallStatus.RINGING.value
