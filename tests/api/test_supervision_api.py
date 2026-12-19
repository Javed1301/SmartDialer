"""API integration tests for read-only supervisory endpoints."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import set_container, AppContainer
from smartdialer.application.supervision.alerts.models import AnomalyAlert, AnomalyType, AlertSeverity
from smartdialer.core.config import get_settings
from smartdialer.core.security import UserRole, create_access_token


@pytest_asyncio.fixture
async def supervision_client(async_engine, session_factory):
    """Test client configured with in-memory database, supervisory layer, and admin auth."""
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
async def test_get_supervision_status_endpoint(supervision_client: AsyncClient):
    """Verify GET /api/supervision/status returns valid health assessment."""
    resp = await supervision_client.get("/api/supervision/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "overall_status" in data
    assert "active_alerts_count" in data
    assert "unresolved_calls_count" in data
    assert "quarantined_agents_count" in data
    assert "correlation_id" in data


@pytest.mark.asyncio
async def test_get_campaign_supervisory_report_and_alerts(supervision_client: AsyncClient):
    """Verify campaign report and alerts endpoints."""
    # 1. Create a campaign first
    camp_payload = {
        "name": "Supervision Test Campaign",
        "dialing_mode": "PREDICTIVE",
        "max_concurrent_calls": 12,
        "target_abandonment_rate": 0.03,
        "max_attempts_per_borrower": 3,
        "cooldown_period_seconds": 1800,
        "provider_name": "mock_a",
    }
    c_resp = await supervision_client.post("/api/campaigns", json=camp_payload)
    assert c_resp.status_code == 201
    camp_id = c_resp.json()["id"]

    # 2. Query campaign report
    rep_resp = await supervision_client.get(f"/api/supervision/campaigns/{camp_id}")
    assert rep_resp.status_code == 200
    rep_data = rep_resp.json()
    assert rep_data["campaign_id"] == camp_id
    assert "overall_status" in rep_data
    assert "agent_results" in rep_data
    assert "CampaignSupervisorAgent" in rep_data["agent_results"]
    assert "PacingAnalystAgent" in rep_data["agent_results"]
    assert "ProviderHealthAgent" in rep_data["agent_results"]
    assert "ReconciliationAgent" in rep_data["agent_results"]
    assert "SafetyAuditAgent" in rep_data["agent_results"]

    # 3. Query campaign alerts
    alt_resp = await supervision_client.get(f"/api/supervision/campaigns/{camp_id}/alerts")
    assert alt_resp.status_code == 200
    assert isinstance(alt_resp.json(), list)


@pytest.mark.asyncio
async def test_get_reconciliation_supervision(supervision_client: AsyncClient):
    """Verify GET /api/supervision/reconciliation."""
    resp = await supervision_client.get("/api/supervision/reconciliation")
    assert resp.status_code == 200
    data = resp.json()
    assert "unresolved_count" in data
    assert "quarantined_agents_count" in data
    assert "cases" in data
    assert "recommendations" in data


@pytest.mark.asyncio
async def test_get_provider_supervision(supervision_client: AsyncClient):
    """Verify GET /api/supervision/providers."""
    resp = await supervision_client.get("/api/supervision/providers")
    assert resp.status_code == 200
    data = resp.json()
    assert "providers" in data
    assert "circuit_states" in data
    assert "mock_a" in data["providers"]
    assert "mock_b" in data["providers"]
    assert "overall_provider_health" in data


@pytest.mark.asyncio
async def test_get_safety_audit(supervision_client: AsyncClient):
    """Verify GET /api/supervision/safety-audit."""
    resp = await supervision_client.get("/api/supervision/safety-audit")
    assert resp.status_code == 200
    data = resp.json()
    assert "overall_status" in data
    assert "invariants_audited" in data
    assert "findings" in data
    assert "recommendations" in data


@pytest.mark.asyncio
async def test_supervision_endpoints_reject_modifying_methods(supervision_client: AsyncClient):
    """Verify supervisory endpoints reject POST, PUT, DELETE (HTTP 405 Method Not Allowed)."""
    post_resp = await supervision_client.post("/api/supervision/status", json={})
    assert post_resp.status_code == 405

    put_resp = await supervision_client.put("/api/supervision/reconciliation", json={})
    assert put_resp.status_code == 405

    delete_resp = await supervision_client.delete("/api/supervision/providers")
    assert delete_resp.status_code == 405
