"""FastAPI application dependencies and service registry."""
from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from smartdialer.agentic.service import AgenticInvestigationService
from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.application.allocation.lease import ReservationLeaseService
from smartdialer.application.approvals import ApprovalQueueService
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor
from smartdialer.application.pacing.engine import PredictivePacingEngine
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.supervision.alerts.alert_sink import DatabaseAlertSink, IAlertSink
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.core.config import get_settings
from smartdialer.infrastructure.persistence.database import (
    create_engine_for_url,
    create_session_factory,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry
from smartdialer.infrastructure.recovery.recovery_service import RecoveryService
from smartdialer.infrastructure.redis import (
    AgentPresenceStore,
    RedisCache,
    RedisClientManager,
    RedisRateLimiter,
)
from smartdialer.infrastructure.workers.campaign_scheduler import CampaignSchedulerService
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor


class AppContainer:
    """Singleton container managing database engines, registries, and background services."""

    def __init__(self, database_url: Optional[str] = None):
        settings = get_settings()
        self.database_url = database_url or settings.database_url
        self.engine: AsyncEngine = create_engine_for_url(self.database_url)
        self.session_factory: async_sessionmaker[AsyncSession] = create_session_factory(self.engine)

        # Provider Registry (secrets pulled from Settings / env)
        self.provider_registry = TelecomProviderRegistry()
        self.mock_a = MockProviderA(
            name="mock_a",
            latency_seconds=0.0,
            webhook_secret=settings.webhook_secret_mock_a,
        )
        self.mock_b = MockProviderB(
            name="mock_b",
            latency_seconds=0.0,
            webhook_secret=settings.webhook_secret_mock_b,
        )
        self.provider_registry.register(self.mock_a, set_as_default=True)
        self.provider_registry.register(self.mock_b)

        # Circuit Breaker Registry
        self.circuit_breaker_registry = CircuitBreakerRegistry()

        # Redis Infrastructure (advisory presence, rate limiting, short-TTL cache)
        self.redis_manager = RedisClientManager(redis_url=settings.redis_url)
        self.agent_presence = AgentPresenceStore(self.redis_manager)
        self.rate_limiter = RedisRateLimiter(self.redis_manager)
        self.redis_cache = RedisCache(self.redis_manager)

        # ML Predictor & Drift Monitor (advisory answer-probability estimation)
        self.ml_predictor = AnswerProbabilityPredictor(model_path=settings.ml_model_path)
        self.drift_monitor = DriftMonitor()

        # Application Services
        self.lease_service = ReservationLeaseService(self.session_factory)
        self.event_processor = ProviderEventProcessor(self.session_factory)
        self.call_allocator = CallAllocator(self.session_factory)
        self.pacing_engine = PredictivePacingEngine()
        self.safety_controller = SafetyController(self.circuit_breaker_registry)

        # Worker Services (Outbox Dispatcher, Recovery, Scheduler)
        self.outbox_dispatcher = OutboxDispatcherService(
            session_factory=self.session_factory,
            provider_registry=self.provider_registry,
            circuit_breaker_registry=self.circuit_breaker_registry,
            batch_size=settings.outbox_batch_size,
        )
        self.recovery_service = RecoveryService(
            session_factory=self.session_factory,
            provider_registry=self.provider_registry,
            lease_service=self.lease_service,
        )
        self.campaign_scheduler = CampaignSchedulerService(
            session_factory=self.session_factory,
            pacing_engine=self.pacing_engine,
            safety_controller=self.safety_controller,
            call_allocator=self.call_allocator,
            ml_predictor=self.ml_predictor,
            drift_monitor=self.drift_monitor,
        )

        # Supervisory Layer (Advisory & Observational Only)
        self.read_only_telemetry = ReadOnlyTelemetryService(
            session_factory=self.session_factory,
            provider_registry=self.provider_registry,
            circuit_breaker_registry=self.circuit_breaker_registry,
        )
        self.alert_sink = DatabaseAlertSink(self.session_factory)
        self.supervisory_orchestrator = SupervisoryOrchestrator(
            telemetry_service=self.read_only_telemetry,
            alert_sink=self.alert_sink,
        )

        # Agentic AI Investigation Service (LangGraph + LangFuse + deterministic fallback)
        self.agentic_service = AgenticInvestigationService(
            session_factory=self.session_factory,
            telemetry_service=self.read_only_telemetry,
            supervisory_orchestrator=self.supervisory_orchestrator,
            ml_predictor=self.ml_predictor,
            drift_monitor=self.drift_monitor,
            settings=settings,
        )

        # Human-in-the-Loop Approval Queue
        self.approval_service = ApprovalQueueService(
            session_factory=self.session_factory,
            tracer=self.agentic_service.tracer,
        )


_container: Optional[AppContainer] = None


def get_container(database_url: Optional[str] = None) -> AppContainer:
    """Retrieve or initialize the global AppContainer singleton."""
    global _container
    if _container is None or (database_url and _container.database_url != database_url):
        _container = AppContainer(database_url)
    return _container


def set_container(container: AppContainer) -> None:
    """Explicitly set global container (used in test fixtures)."""
    global _container
    _container = container


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for providing request-scoped database sessions."""
    container = get_container()
    async with container.session_factory() as session:
        yield session


def get_provider_registry() -> TelecomProviderRegistry:
    return get_container().provider_registry


def get_event_processor() -> ProviderEventProcessor:
    return get_container().event_processor


def get_recovery_service() -> RecoveryService:
    return get_container().recovery_service


def get_outbox_dispatcher() -> OutboxDispatcherService:
    return get_container().outbox_dispatcher


def get_campaign_scheduler() -> CampaignSchedulerService:
    return get_container().campaign_scheduler


def get_call_allocator() -> CallAllocator:
    return get_container().call_allocator


def get_pacing_engine() -> PredictivePacingEngine:
    return get_container().pacing_engine


def get_safety_controller() -> SafetyController:
    return get_container().safety_controller


def get_supervisory_orchestrator() -> SupervisoryOrchestrator:
    return get_container().supervisory_orchestrator


def get_alert_sink() -> IAlertSink:
    return get_container().alert_sink


def get_read_only_telemetry() -> ReadOnlyTelemetryService:
    return get_container().read_only_telemetry


def get_redis_manager() -> RedisClientManager:
    return get_container().redis_manager


def get_agent_presence() -> AgentPresenceStore:
    return get_container().agent_presence


def get_rate_limiter() -> RedisRateLimiter:
    return get_container().rate_limiter


def get_redis_cache() -> RedisCache:
    return get_container().redis_cache


def get_ml_predictor() -> AnswerProbabilityPredictor:
    return get_container().ml_predictor


def get_drift_monitor() -> DriftMonitor:
    return get_container().drift_monitor


def get_agentic_service() -> AgenticInvestigationService:
    return get_container().agentic_service


def get_approval_service() -> ApprovalQueueService:
    return get_container().approval_service
