"""Scenario Runner coordinating execution of Scenarios A, B, C, D and mode comparisons."""
import asyncio
from datetime import datetime
from typing import Dict, Any, Tuple, Optional

from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.engine import DiscreteEventSimulationEngine
from smartdialer.simulation.metrics import SimulationMetrics
from smartdialer.simulation.scenarios import (
    create_scenario_a_config,
    create_scenario_b_config,
    create_scenario_c_config,
    create_scenario_d_config,
)


class ScenarioRunner:
    """
    Executes scenarios and fair comparisons between Progressive and Predictive dialing modes.
    """

    @classmethod
    async def run_scenario(cls, config: SimulationConfig) -> SimulationMetrics:
        """Run a single scenario configuration to completion."""
        engine = DiscreteEventSimulationEngine(config)
        try:
            await engine.initialize()
            metrics = await engine.run()
            return metrics
        finally:
            await engine.close()

    @classmethod
    async def run_mode_comparison(
        cls,
        scenario_factory,
        duration_seconds: float = 300.0,
        num_agents: int = 20,
        num_borrowers: int = 300,
        seed: int = 42,
    ) -> Dict[str, Any]:
        """
        Execute both Progressive and Predictive modes with identical initial campaign workload,
        identical provider conditions, and identical random seed.
        """
        prog_config = scenario_factory(
            dialing_mode=DialingMode.PROGRESSIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        )
        pred_config = scenario_factory(
            dialing_mode=DialingMode.PREDICTIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        )

        prog_metrics = await cls.run_scenario(prog_config)
        pred_metrics = await cls.run_scenario(pred_config)

        diff = {
            "progressive": prog_metrics.to_dict(),
            "predictive": pred_metrics.to_dict(),
            "comparison": {
                "utilization_delta": round(pred_metrics.agent_utilization - prog_metrics.agent_utilization, 4),
                "calls_attempted_ratio": round(pred_metrics.calls_attempted / max(1, prog_metrics.calls_attempted), 2),
                "connected_calls_delta": pred_metrics.calls_connected - prog_metrics.calls_connected,
                "completed_calls_delta": pred_metrics.calls_completed - prog_metrics.calls_completed,
                "unassigned_answers_progressive": prog_metrics.unassigned_answer_violations,
                "unassigned_answers_predictive": pred_metrics.unassigned_answer_violations,
                "safety_rejections_predictive": pred_metrics.rejected_proposals,
                "overdial_violations_progressive": prog_metrics.overdial_violations,
                "overdial_violations_predictive": pred_metrics.overdial_violations,
            },
        }
        return diff

    @classmethod
    async def run_full_suite(
        cls,
        duration_seconds: float = 180.0,
        num_agents: int = 15,
        num_borrowers: int = 200,
        seed: int = 42,
    ) -> Dict[str, Any]:
        """Run all four scenarios and compile comprehensive results."""
        results = {}

        # 1. Scenario A
        metrics_a = await cls.run_scenario(create_scenario_a_config(
            dialing_mode=DialingMode.PREDICTIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        ))
        results["scenario_a"] = metrics_a.to_dict()

        # 2. Scenario B
        metrics_b = await cls.run_scenario(create_scenario_b_config(
            dialing_mode=DialingMode.PREDICTIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        ))
        results["scenario_b"] = metrics_b.to_dict()

        # 3. Scenario C
        metrics_c = await cls.run_scenario(create_scenario_c_config(
            dialing_mode=DialingMode.PREDICTIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        ))
        results["scenario_c"] = metrics_c.to_dict()

        # 4. Scenario D
        metrics_d = await cls.run_scenario(create_scenario_d_config(
            dialing_mode=DialingMode.PREDICTIVE,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        ))
        results["scenario_d"] = metrics_d.to_dict()

        # 5. Progressive vs Predictive comparison (on Scenario B)
        comp_b = await cls.run_mode_comparison(
            create_scenario_b_config,
            duration_seconds=duration_seconds,
            num_agents=num_agents,
            num_borrowers=num_borrowers,
            seed=seed,
        )
        results["progressive_vs_predictive"] = comp_b

        return results
