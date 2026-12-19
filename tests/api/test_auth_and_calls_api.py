"""API tests for Auth/RBAC, /api/calls, overdial_multiplier, /health/ready, and /metrics."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import get_settings


@pytest_asyncio.fixture
async def client(async_engine, session_factory):
    container = AppContainer()
    container.engine = async_engine
    container.session_factory = session_factory
    container.lease_service.session_factory = session_factory
    container.event_processor.session_factory = session_factory
    container.call_allocator.session_factory = session_factory
    container.safety_controller.session_factory = session_factory
    container.recovery_service.session_factory = session_factory
    container.outbox_dispatcher.session_factory = session_factory
    container.read_only_telemetry._session_factory = session_factory
    container.alert_sink._session_factory = session_factory
    set_container(container)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    resp = await client.post("/api/auth/token", json={"username": username, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_auth_and_rbac_enforcement(client: AsyncClient):
    settings = get_settings()

    # Unauthenticated requests rejected
    assert (await client.get("/api/campaigns")).status_code == 401
    assert (await client.post("/api/dialer/run", json={"campaign_id": 1})).status_code == 401

    # Invalid login rejected
    bad = await client.post("/api/auth/token", json={"username": "admin", "password": "bad"})
    assert bad.status_code == 401

    # Viewer can read, cannot mutate
    viewer_headers = await _login(client, settings.viewer_username, settings.viewer_password)
    me = await client.get("/api/auth/me", headers=viewer_headers)
    assert me.status_code == 200 and me.json()["role"] == "viewer"
    assert (await client.get("/api/campaigns", headers=viewer_headers)).status_code == 200
    assert (await client.post("/api/campaigns", json={"name": "Blocked"}, headers=viewer_headers)).status_code == 403
    assert (await client.post("/api/dialer/run", json={"campaign_id": 1}, headers=viewer_headers)).status_code == 403

    # Admin can create campaign
    admin_headers = await _login(client, settings.admin_username, settings.admin_password)
    ok = await client.post("/api/campaigns", json={"name": "Allowed Camp"}, headers=admin_headers)
    assert ok.status_code == 201


@pytest.mark.asyncio
async def test_calls_api_pii_masking_and_overdial_multiplier(client: AsyncClient):
    settings = get_settings()
    headers = await _login(client, settings.supervisor_username, settings.supervisor_password)

    camp_resp = await client.post(
        "/api/campaigns",
        json={"name": "Calls API Camp", "dialing_mode": "PREDICTIVE", "max_concurrent_calls": 5},
        headers=headers,
    )
    camp_id = camp_resp.json()["id"]

    await client.post(
        "/api/agents",
        json={"name": "Agent One", "campaign_id": camp_id, "status": "AVAILABLE"},
        headers=headers,
    )
    b_resp = await client.post(
        "/api/borrowers",
        json={"campaign_id": camp_id, "name": "Alice Smith", "phone_number": "+15559991234"},
        headers=headers,
    )
    assert b_resp.status_code == 201
    assert b_resp.json()["phone_number"] == "***-***-1234"
    assert b_resp.json()["name"] == "A*** S***"

    # Invalid overdial_multiplier < 1.0 rejected
    bad_run = await client.post(
        "/api/dialer/run",
        json={"campaign_id": camp_id, "overdial_multiplier": 0.5},
        headers=headers,
    )
    assert bad_run.status_code == 422

    # Valid run with extreme multiplier is still strictly clamped by SafetyController
    run_resp = await client.post(
        "/api/dialer/run",
        json={"campaign_id": camp_id, "overdial_multiplier": 10.0},
        headers=headers,
    )
    assert run_resp.status_code == 200
    assert run_resp.json()["authorized_calls"] <= 5
    assert run_resp.json()["allocated_calls"] == 1

    # /api/calls lists masked call record
    calls_resp = await client.get(f"/api/calls?campaign_id={camp_id}", headers=headers)
    assert calls_resp.status_code == 200
    data = calls_resp.json()
    assert data["total"] == 1
    item = data["items"][0]
    assert item["borrower_phone_masked"] == "***-***-1234"
    assert item["borrower_name_masked"] == "A*** S***"
    assert "9991234" not in str(item)

    # Single call fetch + 404 check
    assert (await client.get(f"/api/calls/{item['id']}", headers=headers)).status_code == 200
    assert (await client.get("/api/calls/999999", headers=headers)).status_code == 404


@pytest.mark.asyncio
async def test_health_ready_and_metrics(client: AsyncClient):
    ready = await client.get("/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["database"] == "ok"
    assert "outbox_dispatcher_running" in body

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert "smartdialer_dialer_cycles_total" in metrics.text
