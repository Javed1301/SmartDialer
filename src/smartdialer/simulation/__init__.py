"""Discrete-Event Simulation Package for SmartDialer (Milestone 7)."""
from smartdialer.simulation.benchmarks.load_benchmark import BenchmarkScaleResult, LoadBenchmarkRunner
from smartdialer.simulation.circuit_breaker import SimulatedCircuitBreaker, SimulatedCircuitBreakerRegistry
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.configuration import DynamicPeriodConfig, SimulationConfig
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.metrics import SimulationMetrics, SimulationMetricsCollector
from smartdialer.simulation.models import EventPriority, EventType, SimulationEvent
from smartdialer.simulation.providers.simulated_provider import SimulatedTelecomProvider
from smartdialer.simulation.reporting import SimulationReportGenerator
from smartdialer.simulation.scenario_runner import ScenarioRunner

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
