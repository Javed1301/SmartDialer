"""Discrete-Event Simulation Package for SmartDialer (Milestone 7)."""
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.models import SimulationEvent, EventType, EventPriority
from smartdialer.simulation.configuration import SimulationConfig, DynamicPeriodConfig
from smartdialer.simulation.circuit_breaker import SimulatedCircuitBreaker, SimulatedCircuitBreakerRegistry
from smartdialer.simulation.providers.simulated_provider import SimulatedTelecomProvider
from smartdialer.simulation.metrics import SimulationMetricsCollector, SimulationMetrics
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.simulation.scenario_runner import ScenarioRunner
from smartdialer.simulation.reporting import SimulationReportGenerator
from smartdialer.simulation.benchmarks.load_benchmark import LoadBenchmarkRunner, BenchmarkScaleResult

__all__ = [
    "SimulatedClock",
    "SimulationEventQueue",
    "SimulationEvent",
    "EventType",
    "EventPriority",
    "SimulationConfig",
    "DynamicPeriodConfig",
    "SimulatedCircuitBreaker",
    "SimulatedCircuitBreakerRegistry",
    "SimulatedTelecomProvider",
    "SimulationMetricsCollector",
    "SimulationMetrics",
    "DiscreteEventSimulationEngine",
    "ScenarioRunner",
    "SimulationReportGenerator",
    "LoadBenchmarkRunner",
    "BenchmarkScaleResult",
]
