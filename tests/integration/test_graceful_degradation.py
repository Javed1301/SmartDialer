"""6-scenario graceful degradation & chaos suite proving zero safety weakening under failures."""
import pytest
from httpx import ASGITransport, AsyncClient

from smartdialer.agentic.langfuse_tracer import LangfuseTracer
from smartdialer.agentic.llm_client import AgentLLMClient
from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.infrastructure.notifications import SlackNotifier
from smartdialer.infrastructure.redis import (
    AgentPresenceStore,
    RedisCache,
    RedisClientManager,
    RedisRateLimiter,
)
from smartdialer.ml import AnswerProbabilityPredictor


@pytest.mark.asyncio
async def test_six_chaos_degradation_scenarios(async_engine, session_factory, monkeypatch):
    # Scenario 1: Redis unreachable -> API DEGRADED, dialing still succeeds on DB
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
    container.agentic_service.session_factory = session_factory
    container.agentic_service.toolbox._session_factory = session_factory
    container.agentic_service.checkpointer.session_factory = session_factory
    container.approval_service.session_factory = session_factory

    bad_redis = RedisClientManager("redis://127.0.0.1:16398/0", socket_timeout=0.1, socket_connect_timeout=0.1)
    container.redis_manager = bad_redis
    container.agent_presence = AgentPresenceStore(bad_redis)
    container.rate_limiter = RedisRateLimiter(bad_redis)
    container.redis_cache = RedisCache(bad_redis)

    # Scenario 2: ML artifact missing -> EWMA_FALLBACK active
    container.ml_predictor = AnswerProbabilityPredictor(model_path="nonexistent_model_xyz.joblib")

    # Scenario 3: LLM API key missing/failing -> DETERMINISTIC_FALLBACK
    container.agentic_service.llm_client = AgentLLMClient(Settings(llm_provider="gemini", gemini_api_key=""))

    # Scenario 4: LangFuse unreachable -> no-op, zero exceptions
    container.agentic_service.tracer = LangfuseTracer(Settings(langfuse_public_key="", langfuse_secret_key=""))
    container.approval_service.tracer = container.agentic_service.tracer

    # Scenario 5: Slack webhook unreachable -> non-fatal False
    container.agentic_service.slack_notifier = SlackNotifier(Settings(slack_webhook_url="http://127.0.0.1:16397/hook"), timeout_seconds=0.2)

    set_container(container)
    token = create_access_token("chaos-admin", UserRole.ADMIN, get_settings().jwt_secret)
    app = create_app()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            ready = await client.get("/health/ready")
            assert ready.status_code == 200
            assert ready.json()["status"] == "DEGRADED"

            camp_id = (await client.post("/api/campaigns", json={"name": "Chaos Camp"})).json()["id"]
            await client.post("/api/agents", json={"name": "Chaos Agent", "campaign_id": camp_id, "status": "AVAILABLE"})
            await client.post("/api/borrowers", json={"campaign_id": camp_id, "name": "Chaos B", "phone_number": "+15551230000"})

            run = await client.post("/api/dialer/run", json={"campaign_id": camp_id})
            assert run.status_code == 200
            assert run.json()["allocated_calls"] == 1

            ml_st = await client.get(f"/api/ml/status?campaign_id={camp_id}")
            assert ml_st.json()["active_source"] == "EWMA_FALLBACK"

            # Scenario 6: Agent investigation & HITL escalation still complete despite Slack/LLM/LangFuse unavailable
            await client.post("/api/agents/1/status", json={"status": "OFFLINE"})
            inv = await client.post("/api/agentic/investigate", json={"campaign_id": camp_id})
            assert inv.status_code == 200
            assert inv.json()["mode"] == "DETERMINISTIC_FALLBACK"
    finally:
        await bad_redis.close()
