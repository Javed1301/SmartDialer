"""Tests for Operator Console and Simulation Benchmark endpoints."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import set_container, AppContainer
from smartdialer.core.config import get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.enums import DialingMode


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
async def test_console_route_returns_successfully(api_client: AsyncClient):
    """Verify that GET /console returns HTTP 200 with HTML content and developer links."""
    resp = await api_client.get("/console")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    html = resp.text

    # Verify key interface components are present in DOM
    assert "SmartDialer — Operator Console" in html
    assert "System Overview &amp; Infrastructure Readiness" in html or "System Overview" in html
    assert "Campaign Operations &amp; Safe Dispatch" in html or "Campaign Operations" in html
    assert "Supervisory Health (Read-Only)" in html or "Supervisory Health" in html
    assert "Simulation &amp; Benchmark Explorer" in html or "Simulation" in html

    # Verify Developer Navigation links
    assert 'href="/docs"' in html
    assert 'href="/redoc"' in html
    assert 'href="/health"' in html
    assert 'href="/health/ready"' in html
    assert 'href="/api/supervision/safety-audit"' in html


@pytest.mark.asyncio
async def test_console_static_safety_and_no_pii_exposed(api_client: AsyncClient):
    """Verify that the console template contains zero hardcoded borrower PII or secrets."""
    resp = await api_client.get("/console")
    html = resp.text

    # No hardcoded borrower phone numbers or PII
    assert "555-" not in html
    assert "+1" not in html
    assert "password" not in html.lower()
    assert "secret_key" not in html.lower()

    # Verify XSS escaping helper is embedded in JS
    assert "escapeHtml" in html


@pytest.mark.asyncio
async def test_simulation_benchmarks_api(api_client: AsyncClient):
    """Verify precomputed simulation benchmarks endpoint and metadata."""
    # 1. List benchmarks
    list_resp = await api_client.get("/api/simulation/benchmarks")
    assert list_resp.status_code == 200
    data = list_resp.json()
    assert data["is_precomputed_simulation"] is True
    assert "offline" in data["note"].lower()
    benchmark_ids = [b["id"] for b in data["benchmarks"]]
    assert "scenario_a" in benchmark_ids
    assert "scenario_b" in benchmark_ids
    assert "scenario_c" in benchmark_ids
    assert "scenario_d" in benchmark_ids
    assert "progressive_vs_predictive" in benchmark_ids
    assert "load_benchmark" in benchmark_ids

    # 2. Get Scenario A benchmark artifact
    scen_a_resp = await api_client.get("/api/simulation/benchmarks/scenario_a")
    assert scen_a_resp.status_code == 200
    scen_a = scen_a_resp.json()
    assert scen_a["is_precomputed_simulation"] is True
    assert "SYNTHETIC SIMULATION BENCHMARK" in scen_a["disclaimer"]
    assert scen_a["results"]["scenario_name"] == "Scenario_A_LowAnswer_PREDICTIVE"
    assert scen_a["results"]["is_safe"] is True

    # 3. Path traversal or invalid benchmark rejection
    err_resp = await api_client.get("/api/simulation/benchmarks/invalid_benchmark_name")
    assert err_resp.status_code == 404

    traversal_resp = await api_client.get("/api/simulation/benchmarks/..%2F..%2Falembic.ini")
    assert traversal_resp.status_code == 404


@pytest.mark.asyncio
async def test_existing_backend_apis_remain_unaffected(api_client: AsyncClient):
    """Verify that mounting the console router does not affect existing core backend APIs."""
    # /health
    h_resp = await api_client.get("/health")
    assert h_resp.status_code == 200
    assert h_resp.json() == {"status": "HEALTHY", "service": "smartdialer"}

    # /health/ready
    r_resp = await api_client.get("/health/ready")
    assert r_resp.status_code == 200
    assert "recovery_service_running" in r_resp.json()

    # /api/dialer/status
    d_resp = await api_client.get("/api/dialer/status")
    assert d_resp.status_code == 200
    assert d_resp.json()["status"] == "OPERATIONAL"

    # /api/supervision/providers
    p_resp = await api_client.get("/api/supervision/providers")
    assert p_resp.status_code == 200
    assert "circuit_states" in p_resp.json()


@pytest.mark.asyncio
async def test_dialer_execution_uses_actual_schema(api_client: AsyncClient):
    """Verify that dialer cycle execution uses the actual DialerRunRequest schema."""
    # 1. Create active campaign
    camp_resp = await api_client.post(
        "/api/campaigns",
        json={
            "name": "Console Execution Test Campaign",
            "dialing_mode": "PREDICTIVE",
            "max_concurrent_calls": 5,
            "target_abandonment_rate": 0.03,
            "max_attempts_per_borrower": 3,
            "cooldown_period_seconds": 60,
            "provider_name": "mock_a",
        },
    )
    assert camp_resp.status_code == 201
    campaign_id = camp_resp.json()["id"]

    # 2. Execute dialer cycle with actual schema: campaign_id and overdial_multiplier
    run_resp = await api_client.post(
        "/api/dialer/run",
        json={
            "campaign_id": campaign_id,
            "overdial_multiplier": 1.5,
        },
    )
    assert run_resp.status_code == 200
    result = run_resp.json()

    # Authoritative response fields
    assert result["campaign_id"] == campaign_id
    assert result["decision"] in ["APPROVE", "REDUCE", "REJECT", "PROGRESSIVE_FALLBACK"]
    assert "proposed_calls" in result
    assert "authorized_calls" in result
    assert "allocated_calls" in result
    assert "available_agents" in result
    assert "ringing_calls" in result
    assert "reason" in result
    assert "decision_timestamp" in result
    assert "allocated_call_ids" in result
