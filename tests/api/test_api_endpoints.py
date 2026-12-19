"""API endpoint tests for Campaign, Agent, Borrower, Dialer, and Webhook management."""
import hashlib
import hmac
import json
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import set_container, AppContainer
from smartdialer.core.config import get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.models import Base
from smartdialer.domain.enums import AgentStatus, DialingMode, CampaignStatus


@pytest_asyncio.fixture
async def api_client(async_engine, session_factory):
    """Async test client with isolated SQLite database, test container, and admin auth."""
    container = AppContainer()
    container.engine = async_engine
    container.session_factory = session_factory
    container.lease_service.session_factory = session_factory
    container.event_processor.session_factory = session_factory
    container.call_allocator.session_factory = session_factory
    container.safety_controller.session_factory = session_factory
    container.recovery_service.session_factory = session_factory
    container.outbox_dispatcher.session_factory = session_factory
    set_container(container)

    settings = get_settings()
    token = create_access_token("test-admin", UserRole.ADMIN, settings.jwt_secret)
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_campaign_crud_endpoints(api_client: AsyncClient):
    """Test campaign creation, listing, retrieval, pausing, and resuming."""
    # 1. Create campaign
    create_payload = {
        "name": "Collections Q1",
        "dialing_mode": "PROGRESSIVE",
        "max_concurrent_calls": 15,
        "target_abandonment_rate": 0.03,
        "max_attempts_per_borrower": 3,
        "cooldown_period_seconds": 1800,
        "provider_name": "mock_a",
    }
    resp = await api_client.post("/api/campaigns", json=create_payload)
    assert resp.status_code == 201
    camp_data = resp.json()
    assert camp_data["name"] == "Collections Q1"
    assert camp_data["status"] == "ACTIVE"
    campaign_id = camp_data["id"]

    # 2. Duplicate campaign name rejection
    dup_resp = await api_client.post("/api/campaigns", json=create_payload)
    assert dup_resp.status_code == 409

    # 3. Get campaign
    get_resp = await api_client.get(f"/api/campaigns/{campaign_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == campaign_id

    # 4. List campaigns
    list_resp = await api_client.get("/api/campaigns")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) >= 1

    # 5. Pause campaign
    pause_resp = await api_client.post(f"/api/campaigns/{campaign_id}/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["status"] == "PAUSED"

    # 6. Resume campaign
    resume_resp = await api_client.post(f"/api/campaigns/{campaign_id}/resume")
    assert resume_resp.status_code == 200
    assert resume_resp.json()["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_agent_endpoints(api_client: AsyncClient):
    """Test agent creation, listing, status update, and heartbeats."""
    # Create campaign first
    camp_resp = await api_client.post("/api/campaigns", json={"name": "Agent Test Camp"})
    camp_id = camp_resp.json()["id"]

    # 1. Create agent
    agent_resp = await api_client.post("/api/agents", json={
        "name": "Alice Operator",
        "campaign_id": camp_id,
        "status": "AVAILABLE",
    })
    assert agent_resp.status_code == 201
    agent_data = agent_resp.json()
    assert agent_data["name"] == "Alice Operator"
    assert agent_data["status"] == "AVAILABLE"
    agent_id = agent_data["id"]

    # 2. Get agent
    get_resp = await api_client.get(f"/api/agents/{agent_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == agent_id

    # 3. Agent heartbeat
    hb_resp = await api_client.post(f"/api/agents/{agent_id}/heartbeat")
    assert hb_resp.status_code == 200
    assert hb_resp.json()["agent_id"] == agent_id
    assert hb_resp.json()["status"] == "AVAILABLE"

    # 4. Set agent status
    st_resp = await api_client.post(f"/api/agents/{agent_id}/status", json={"status": "PAUSED"})
    assert st_resp.status_code == 200
    assert st_resp.json()["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_borrower_endpoints(api_client: AsyncClient):
    """Test borrower creation, listing, and retrieval."""
    camp_resp = await api_client.post("/api/campaigns", json={"name": "Borrower Camp"})
    camp_id = camp_resp.json()["id"]

    # 1. Create borrower
    b_resp = await api_client.post("/api/borrowers", json={
        "campaign_id": camp_id,
        "name": "Jane Debtor",
        "phone_number": "+18005550188",
    })
    assert b_resp.status_code == 201
    b_data = b_resp.json()
    assert b_data["phone_number"] == "***-***-0188"
    assert b_data["name"] == "J*** D***"
    assert b_data["status"] == "PENDING"
    b_id = b_data["id"]

    # 2. Get borrower
    get_b = await api_client.get(f"/api/borrowers/{b_id}")
    assert get_b.status_code == 200
    assert get_b.json()["id"] == b_id

    # 3. List borrowers
    list_b = await api_client.get(f"/api/borrowers?campaign_id={camp_id}")
    assert list_b.status_code == 200
    assert len(list_b.json()) == 1


@pytest.mark.asyncio
async def test_dialer_endpoints(api_client: AsyncClient):
    """Test dialer cycle execution and system status."""
    camp_resp = await api_client.post("/api/campaigns", json={"name": "Dialer Test Camp"})
    camp_id = camp_resp.json()["id"]

    # Add available agent
    await api_client.post("/api/agents", json={
        "name": "Agent 1",
        "campaign_id": camp_id,
        "status": "AVAILABLE",
    })
    # Add pending borrower
    await api_client.post("/api/borrowers", json={
        "campaign_id": camp_id,
        "name": "Borrower 1",
        "phone_number": "+18005550199",
    })

    # Execute dialer cycle
    run_resp = await api_client.post("/api/dialer/run", json={"campaign_id": camp_id})
    assert run_resp.status_code == 200
    run_data = run_resp.json()
    assert run_data["campaign_id"] == camp_id
    assert run_data["decision"] in ["APPROVE", "REDUCE", "PROGRESSIVE_FALLBACK"]
    assert run_data["allocated_calls"] == 1

    # Check status
    st_resp = await api_client.get("/api/dialer/status")
    assert st_resp.status_code == 200
    assert st_resp.json()["status"] == "OPERATIONAL"


@pytest.mark.asyncio
async def test_webhook_ingest_flow(api_client: AsyncClient):
    """Test webhook ingestion: authentication, payload validation, and persistence."""
    # 1. Unknown provider rejection
    resp = await api_client.post(
        "/api/providers/unknown_carrier/events",
        json={"event_type": "RINGING"},
    )
    assert resp.status_code == 404

    # 2. Missing authentication rejection
    resp = await api_client.post(
        "/api/providers/mock_a/events",
        json={"event_type": "RINGING"},
    )
    assert resp.status_code == 401

    # 3. Invalid authentication rejection
    resp = await api_client.post(
        "/api/providers/mock_a/events",
        json={"event_type": "RINGING"},
        headers={"X-Provider-Signature": "invalid-token"},
    )
    assert resp.status_code == 401

    # 4. Valid authentication with test signature
    payload = {
        "event_id": "evt_test_100",
        "provider_call_id": "call_mock_1",
        "event_type": "RINGING",
    }
    raw_bytes = json.dumps(payload).encode("utf-8")
    expected_mac = hmac.new(b"secret-mock-a", raw_bytes, hashlib.sha256).hexdigest()

    ok_resp = await api_client.post(
        "/api/providers/mock_a/events",
        content=raw_bytes,
        headers={
            "Content-Type": "application/json",
            "X-Provider-Signature": f"sha256={expected_mac}",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] in ["PROCESSED", "IGNORED"]
