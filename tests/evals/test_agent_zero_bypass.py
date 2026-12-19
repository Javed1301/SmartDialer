"""Architectural zero-bypass tests proving LangGraph agents have no operational dispatch authority."""
import ast
from pathlib import Path

from smartdialer.agentic.service import AgenticInvestigationService
from smartdialer.application.allocation.allocator import CallAllocator
from smartdialer.application.safety.controller import SafetyController
from smartdialer.application.supervision.alerts.alert_sink import DatabaseAlertSink
from smartdialer.application.supervision.orchestrator import SupervisoryOrchestrator
from smartdialer.application.supervision.telemetry import ReadOnlyTelemetryService
from smartdialer.infrastructure.providers.base import ITelecomProvider
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry
from smartdialer.infrastructure.recovery.circuit_breaker import CircuitBreakerRegistry
from smartdialer.infrastructure.workers.outbox_dispatcher import OutboxDispatcherService
from smartdialer.ml import AnswerProbabilityPredictor, DriftMonitor


FORBIDDEN_IMPORTS = (
    "CallAllocator",
    "OutboxDispatcherService",
    "ITelecomProvider",
    "SafetyController",
    "CampaignSchedulerService",
)


def test_agentic_modules_never_import_operational_dispatchers():
    """AST scan verifying zero imports of CallAllocator, OutboxDispatcher, Providers, or SafetyController."""
    agentic_dir = Path("src/smartdialer/agentic")
    for py_file in agentic_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert alias.name not in FORBIDDEN_IMPORTS, (
                        f"Forbidden operational import '{alias.name}' found in {py_file}"
                    )


def test_agentic_service_and_toolbox_hold_no_dispatch_references(session_factory):
    telemetry = ReadOnlyTelemetryService(
        session_factory=session_factory,
        provider_registry=TelecomProviderRegistry(),
        circuit_breaker_registry=CircuitBreakerRegistry(),
    )
    orch = SupervisoryOrchestrator(telemetry, DatabaseAlertSink(session_factory))
    svc = AgenticInvestigationService(
        session_factory=session_factory,
        telemetry_service=telemetry,
        supervisory_orchestrator=orch,
        ml_predictor=AnswerProbabilityPredictor(model_path="missing.joblib"),
        drift_monitor=DriftMonitor(),
    )

    forbidden_types = (CallAllocator, OutboxDispatcherService, ITelecomProvider, SafetyController)
    for obj in (svc, svc.toolbox, svc.llm_client, svc.checkpointer):
        for attr_val in vars(obj).values():
            assert not isinstance(attr_val, forbidden_types)
