"""API tests for HITL approval queue, RBAC, atomic CAS conflict, Slack no-op, and LangFuse feedback."""
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.infrastructure.notifications import SlackNotifier


@pytest_asyncio.fixture
async def hitl_client(async_engine, session_factory):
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

    mock_tracer = MagicMock()
    mock_tracer.is_enabled = True
    mock_tracer.start_trace.return_value = ("lf_trace_hitl_1", None)
    mock_tracer.record_feedback.return_value = True
    container.agentic_service.tracer = mock_tracer
    container.approval_service.tracer = mock_tracer

    set_container(container)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, mock_tracer


@pytest.mark.asyncio
async def test_hitl_escalation_approval_rbac_cas_and_feedback(hitl_client):
    client, mock_tracer = hitl_client
    settings = get_settings()

    sup_token = create_access_token("sup", UserRole.SUPERVISOR, settings.jwt_secret)
    viewer_token = create_access_token("view", UserRole.VIEWER, settings.jwt_secret)
    sup_h = {"Authorization": f"Bearer {sup_token}"}
    view_h = {"Authorization": f"Bearer {viewer_token}"}

    # Create campaign with 0 agents -> investigation finds NO_ELIGIBLE_AGENTS -> ESCALATED_HITL
    camp_id = (
        await client.post("/api/campaigns", json={"name": "HITL Escalation Camp"}, headers=sup_h)
    ).json()["id"]

    inv = await client.post("/api/agentic/investigate", json={"campaign_id": camp_id}, headers=sup_h)
    assert inv.status_code == 200
    assert inv.json()["disposition"] == "ESCALATED_HITL"

    # Approval queue has 1 PENDING item
    listed = await client.get("/api/approvals?status=PENDING", headers=view_h)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    approval_id = listed.json()["items"][0]["approval_id"]

    # Viewer cannot approve or reject (403)
    assert (
        await client.post(f"/api/approvals/{approval_id}/approve", json={"decision_note": "nope"}, headers=view_h)
    ).status_code == 403

    # Supervisor approves -> 200, feedback_score=1.0, LangFuse feedback recorded
    decided = await client.post(
        f"/api/approvals/{approval_id}/approve",
        json={"decision_note": "Verified staffing gap; pausing rollout."},
        headers=sup_h,
    )
    assert decided.status_code == 200
    body = decided.json()
    assert body["status"] == "APPROVED"
    assert body["decided_by"] == "sup"
    assert body["feedback_score"] == 1.0
    mock_tracer.record_feedback.assert_called_once()

    # Second decision on same approval -> 409 Conflict (atomic CAS fence)
    second = await client.post(
        f"/api/approvals/{approval_id}/reject",
        json={"decision_note": "Too late"},
        headers=sup_h,
    )
    assert second.status_code == 409

    stats = await client.get("/api/approvals/stats", headers=view_h)
    assert stats.status_code == 200
    assert stats.json()["approved_count"] == 1
    assert stats.json()["pending_count"] == 0


@pytest.mark.asyncio
async def test_slack_notifier_gracefully_noops_when_unconfigured():
    notifier = SlackNotifier(Settings(slack_webhook_url=""))
    assert notifier.is_enabled is False
    ok = await notifier.notify_escalation(
        approval_id="apr_1",
        investigation_id="inv_1",
        campaign_id=1,
        risk_level="HIGH",
        action_type="ACKNOWLEDGE_ALERT",
        summary="Test summary",
    )
    assert ok is False
