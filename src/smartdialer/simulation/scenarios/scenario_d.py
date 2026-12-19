"""Scenario D — Dynamic Campaign Conditions (Time-varying workloads, outages, and recovery)."""
from typing import List
from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.configuration import SimulationConfig, DynamicPeriodConfig


def create_scenario_d_config(
    dialing_mode: DialingMode = DialingMode.PREDICTIVE,
    duration_seconds: float = 360.0,
    num_agents: int = 20,
    num_borrowers: int = 400,
    seed: int = 42,
) -> SimulationConfig:
    """
    Scenario D specification:
    - Initial (0-120s): 20% answer rate, 120s talk time.
    - Middle (120-240s): 50% answer rate, 150s talk time, provider latency spike (1.5s), 5% carrier error.
    - Final (240-360s): 80% answer rate, 180s talk time, 30% sudden agent drop at 240s,
      temporary provider outage (260s-285s), followed by recovery restoration.
    """
    periods = [
        # Initial Period (0 - 120s)
        DynamicPeriodConfig(
            start_second=0.0,
            end_second=120.0,
            answer_rate=0.20,
            avg_talk_time_seconds=120.0,
            provider_latency_seconds=0.5,
            provider_failure_rate=0.0,
            provider_timeout_rate=0.0,
            is_outage=False,
            active_agent_reduction_pct=0.0,
        ),
        # Middle Period (120 - 240s)
        DynamicPeriodConfig(
            start_second=120.0,
            end_second=240.0,
            answer_rate=0.50,
            avg_talk_time_seconds=150.0,
            provider_latency_seconds=1.5,
            provider_failure_rate=0.05,
            provider_timeout_rate=0.02,
            is_outage=False,
            active_agent_reduction_pct=0.0,
        ),
        # Final Period Part 1: High answer rate & 30% sudden agent drop (240 - 260s)
        DynamicPeriodConfig(
            start_second=240.0,
            end_second=260.0,
            answer_rate=0.80,
            avg_talk_time_seconds=180.0,
            provider_latency_seconds=0.5,
            provider_failure_rate=0.0,
            provider_timeout_rate=0.0,
            is_outage=False,
            active_agent_reduction_pct=0.30,
        ),
        # Final Period Part 2: Temporary carrier outage (260 - 285s)
        DynamicPeriodConfig(
            start_second=260.0,
            end_second=285.0,
            answer_rate=0.80,
            avg_talk_time_seconds=180.0,
            provider_latency_seconds=0.5,
            provider_failure_rate=0.0,
            provider_timeout_rate=0.0,
            is_outage=True,
            active_agent_reduction_pct=0.0,
        ),
        # Final Period Part 3: Carrier restored and system recovers (285 - 360s)
        DynamicPeriodConfig(
            start_second=285.0,
            end_second=360.0,
            answer_rate=0.80,
            avg_talk_time_seconds=180.0,
            provider_latency_seconds=0.5,
            provider_failure_rate=0.0,
            provider_timeout_rate=0.0,
            is_outage=False,
            active_agent_reduction_pct=0.0,
        ),
    ]

    return SimulationConfig(
        scenario_name=f"Scenario_D_Dynamic_{dialing_mode.value}",
        duration_seconds=duration_seconds,
        num_agents=num_agents,
        num_borrowers=num_borrowers,
        dialing_mode=dialing_mode,
        answer_rate=0.20,
        avg_talk_time_seconds=120.0,
        ring_duration_seconds=15.0,
        call_setup_latency_seconds=0.5,
        provider_failure_rate=0.0,
        provider_timeout_rate=0.0,
        safety_margin=0.85,
        turnover_haircut=0.75,
        dynamic_periods=periods,
        seed=seed,
    )
