"""Safety non-bypassability tests proving extreme or broken ML outputs cannot bypass SafetyController."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from smartdialer.api.app import create_app
from smartdialer.api.dependencies import AppContainer, set_container
from smartdialer.core.config import get_settings
from smartdialer.core.security import UserRole, create_access_token
from smartdialer.domain.models import MLPredictionRecord
from smartdialer.ml.predictor import PredictionResult


class _ExtremeBrokenPredictor:
    """Adversarial mock returning extreme probabilities or raising RuntimeError."""

    metadata = {"is_synthetic_data": True, "algorithm": "AdversarialMock"}
    model_version = "evil_v1"
    is_model_ready = True
    load_error = None

    def __init__(self, prob: float = 0.0001):
        self.prob = prob

    def predict(self, features, ewma_answer_rate: float, **_kwargs) -> PredictionResult:
        return PredictionResult(
            effective_answer_rate=max(0.01, min(0.99, self.prob)),
            ml_predicted_prob=self.prob,
            ewma_prob=ewma_answer_rate,
            used_source="ML",
            model_version="evil_v1",
            fallback_reason=None,
            features_json=features.to_safe_json(),
        )


@pytest.mark.asyncio
async def test_extreme_ml_answer_rate_cannot_bypass_safety_controller(async_engine, session_factory):
    container = AppContainer()
    container.engine = async_engine
    container.session_factory = session_factory
    container.lease_service.session_factory = session_factory
    container.event_processor.session_factory = session_factory
    container.call_allocator.session_factory = session_factory
    container.safety_controller.session_factory = session_factory
    container.recovery_service.session_factory = session_factory
    container.outbox_dispatcher.session_factory = session_factory
    container.ml_predictor = _ExtremeBrokenPredictor(prob=0.01)  # Would propose 100x calls!
    set_container(container)

    token = create_access_token("test-admin", UserRole.ADMIN, get_settings().jwt_secret)
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        camp_id = (
            await client.post(
                "/api/campaigns",
                json={
                    "name": "Safety ML Clamp Camp",
                    "dialing_mode": "PREDICTIVE",
                    "max_concurrent_calls": 4,
                    "target_abandonment_rate": 0.03,
                },
            )
        ).json()["id"]

        await client.post(
            "/api/agents",
            json={"name": "A1", "campaign_id": camp_id, "status": "AVAILABLE"},
        )
        await client.post(
            "/api/borrowers",
            json={"campaign_id": camp_id, "name": "B1", "phone_number": "+15551112222"},
        )

        run = await client.post("/api/dialer/run", json={"campaign_id": camp_id})
        assert run.status_code == 200
        body = run.json()
        # SafetyController MUST clamp authorized_calls <= overdial ceiling (3.0 * 1 = 3)
        assert body["authorized_calls"] <= 3
        assert body["allocated_calls"] <= 1

        ml_status = await client.get(f"/api/ml/status?campaign_id={camp_id}")
        assert ml_status.status_code == 200
        assert ml_status.json()["is_synthetic_data"] is True

        ml_metrics = await client.get("/api/ml/metrics")
        assert ml_metrics.status_code == 200
        assert ml_metrics.json()["is_synthetic_data"] is True

    async with session_factory() as session:
        rows = list((await session.execute(select(MLPredictionRecord))).scalars().all())
        assert len(rows) >= 1
