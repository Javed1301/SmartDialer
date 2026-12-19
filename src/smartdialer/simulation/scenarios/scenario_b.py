"""Scenario B — Medium Answer Rate (50% answer rate, 90s talk time)."""
from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.configuration import SimulationConfig


def create_scenario_b_config(
    dialing_mode: DialingMode = DialingMode.PREDICTIVE,
    duration_seconds: float = 300.0,
    num_agents: int = 20,
    num_borrowers: int = 300,
    seed: int = 42,
) -> SimulationConfig:
    """
    Scenario B specification:
    - Answer rate: 50%.
    - Average talk time: 90 seconds.
    - Stable agent availability.
    - Healthy provider.
    """
    return SimulationConfig(
        scenario_name=f"Scenario_B_MedAnswer_{dialing_mode.value}",
        duration_seconds=duration_seconds,
        num_agents=num_agents,
        num_borrowers=num_borrowers,
        dialing_mode=dialing_mode,
        answer_rate=0.50,
        avg_talk_time_seconds=90.0,
        ring_duration_seconds=15.0,
        call_setup_latency_seconds=0.5,
        provider_failure_rate=0.0,
        provider_timeout_rate=0.0,
        safety_margin=0.85,
        turnover_haircut=0.75,
        seed=seed,
    )
