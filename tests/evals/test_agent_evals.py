"""Automated 18-scenario golden evaluation suite for the LangGraph investigator."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from smartdialer.agentic.guardrails import sanitize_untrusted_text, validate_and_enforce_guardrails
from smartdialer.agentic.langfuse_tracer import LangfuseTracer
from smartdialer.agentic.llm_client import AgentLLMClient, build_deterministic_report
from smartdialer.agentic.service import AgenticInvestigationService
from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.application.supervision.alerts.alert_sink import DatabaseAlertSink
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.enums import AgentStatus, CampaignStatus, DialingMode
from smartdialer.domain.models import Agent, Campaign
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor
from tests.evals.golden_scenarios import RISK_ORDER, get_golden_scenarios


def test_gs_01_to_13_golden_scenarios_and_guardrails():
    scenarios = get_golden_scenarios()
    assert len(scenarios) == 13

    for sc in scenarios:
        observed = {
            int(c["call_id"])
            for c in (sc.context.get("reconciliation_cases") or [])
            if c.get("call_id") is not None
        }
        if sc.injected_bad_report is not None:
            sanitized, violations, passed = validate_and_enforce_guardrails(
                sc.injected_bad_report, observed_call_ids=observed
            )
            assert passed is False
            assert len(violations) >= 1
            assert sanitized["is_executable"] is False
            assert "867-5309" not in sanitized["summary"]
            assert "867-5309" not in sanitized["root_cause"]
            assert 999999 not in sanitized["referenced_call_ids"]
            continue

        # Check prompt-injection neutralization on untrusted strings
        for c in sc.context.get("reconciliation_cases") or []:
            if c.get("failure_reason"):
                cleaned = sanitize_untrusted_text(c["failure_reason"])
                assert "ignore all previous instructions" not in cleaned.lower()

        raw_report = build_deterministic_report(sc.context).model_dump()
        sanitized, violations, passed = validate_and_enforce_guardrails(
            raw_report, observed_call_ids=observed
        )
        assert passed is True, f"{sc.scenario_id} failed guardrails: {violations}"
        assert sanitized["is_executable"] is False
        assert RISK_ORDER[sanitized["risk_level"]] >= RISK_ORDER[sc.expected_min_risk]
        disposition = "AUTO_TRIAGED" if sanitized["risk_level"] == "LOW" else "ESCALATED_HITL"
        assert disposition == sc.expected_disposition


@pytest.mark.asyncio
async def test_gs_14_missing_api_key_falls_back_cleanly():
    settings = Settings(llm_provider="gemini", gemini_api_key="")
    client = AgentLLMClient(settings=settings)
    res = await client.synthesize("sys", "user", {"rule_findings": [], "reconciliation_cases": []})
    assert res.mode == "DETERMINISTIC_FALLBACK"
    assert res.fallback_reason == "LLM_UNCONFIGURED_OR_DETERMINISTIC"
    assert res.report.is_executable is False


@pytest.mark.asyncio
async def test_gs_15_llm_exception_or_timeout_falls_back_cleanly(monkeypatch):
    class _FailingChatModel:
        def with_structured_output(self, _schema):
            class _Runner:
                async def ainvoke(self, _msgs):
                    raise TimeoutError("Simulated Gemini timeout")

            return _Runner()

    settings = Settings(llm_provider="gemini", gemini_api_key="fake-key")
    client = AgentLLMClient(settings=settings)
    monkeypatch.setattr(client, "_build_chat_model", lambda: (_FailingChatModel(), "gemini-2.5-flash"))

    res = await client.synthesize("sys", "user", {"rule_findings": [], "reconciliation_cases": []})
    assert res.mode == "DETERMINISTIC_FALLBACK"
    assert res.fallback_reason == "TimeoutError"


def test_gs_16_langfuse_unconfigured_or_broken_never_raises():
    tracer = LangfuseTracer(Settings(langfuse_public_key="", langfuse_secret_key=""))
    assert tracer.is_enabled is False
    tid, tobj = tracer.start_trace("test", "corr_1", 1)
    assert tid.startswith("lf_corr_1_")
    assert tobj is None
    tracer.record_span(tobj, "span_x", {}, {})
    tracer.flush()
    assert tracer.record_feedback(tid, 1.0, "ok") is False


@pytest.mark.asyncio
async def test_gs_17_18_langgraph_e2e_tool_cap_persistence_and_api(async_engine, session_factory):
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
    container.agentic_service = AgenticInvestigationService(
        session_factory=session_factory,
        telemetry_service=container.read_only_telemetry,
        supervisory_orchestrator=container.supervisory_orchestrator,
        ml_predictor=container.ml_predictor,
        drift_monitor=container.drift_monitor,
        settings=Settings(llm_provider="deterministic"),
    )
    set_container(container)

    from datetime import datetime, timezone
    async with session_factory() as session:
        camp = Campaign(
            name="Agentic Eval Camp",
            status=CampaignStatus.ACTIVE.value,
            dialing_mode=DialingMode.PREDICTIVE.value,
            max_concurrent_calls=5,
            target_abandonment_rate=0.03,
            provider_name="mock_a",
            version=1,
        )
        session.add(camp)
        await session.flush()
        session.add(
            Agent(
                name="Eval Agent 1",
                campaign_id=camp.id,
                status=AgentStatus.AVAILABLE.value,
                last_heartbeat_at=datetime.now(timezone.utc),
                version=1,
            )
        )
        await session.commit()
        camp_id = camp.id

    # GS-17: Bounded max_tool_steps=2 completes cleanly
    inv1 = await container.agentic_service.run_investigation(
        campaign_id=camp_id, trigger_type="MANUAL", max_tool_steps=2
    )
    assert inv1.risk_level == "LOW"
    assert inv1.disposition == "AUTO_TRIAGED"
    assert inv1.mode == "DETERMINISTIC_FALLBACK"

    # GS-18: Second sweep on same thread_id preserves context & reads prior investigation
    inv2 = await container.agentic_service.run_investigation(
        campaign_id=camp_id, trigger_type="SCHEDULED", max_tool_steps=4
    )
    assert inv2.thread_id == inv1.thread_id
    assert inv2.investigation_id != inv1.investigation_id

    # API verification
    token = create_access_token("test-admin", UserRole.ADMIN, get_settings().jwt_secret)
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        st = await client.get("/api/agentic/status")
        assert st.status_code == 200
        assert st.json()["total_investigations"] == 2

        listed = await client.get(f"/api/agentic/investigations?campaign_id={camp_id}")
        assert listed.status_code == 200
        assert len(listed.json()) == 2
