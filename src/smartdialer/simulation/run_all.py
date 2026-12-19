"""Command-line script to run all M7 simulation scenarios and benchmarks and generate JSON artifacts."""
import asyncio
import json
import os
import sys

# Ensure src is on path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from smartdialer.domain.enums import DialingMode
from smartdialer.simulation.configuration import SimulationConfig
from smartdialer.simulation.scenario_runner import ScenarioRunner
from smartdialer.simulation.reporting import SimulationReportGenerator
from smartdialer.simulation.scenarios import (
    create_scenario_a_config,
    create_scenario_b_config,
    create_scenario_c_config,
    create_scenario_d_config,
)
from smartdialer.simulation.benchmarks.load_benchmark import LoadBenchmarkRunner


async def main():
    print("=" * 60)
    print("Starting Milestone 7 Full Simulation & Benchmark Suite")
    print("=" * 60)
    results_dir = os.path.abspath("simulation/results")
    os.makedirs(results_dir, exist_ok=True)

    # 1. Scenario A
    print("\n[1/6] Running Scenario A (Low Answer Rate: 20%, 120s talk time)...")
    config_a = create_scenario_a_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=300.0,
        num_agents=20,
        num_borrowers=300,
        seed=42,
    )
    res_a = await ScenarioRunner.run_scenario(config_a)
    dict_a = res_a.to_dict()
    SimulationReportGenerator.save_json(dict_a, os.path.join(results_dir, "scenario_a.json"))
    print(f"  -> Done! Utilization: {dict_a['agent_utilization']:.2%}, Safe: {dict_a['is_safe']}")

    # 2. Scenario B
    print("\n[2/6] Running Scenario B (Medium Answer Rate: 50%, 90s talk time)...")
    config_b = create_scenario_b_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=300.0,
        num_agents=20,
        num_borrowers=300,
        seed=42,
    )
    res_b = await ScenarioRunner.run_scenario(config_b)
    dict_b = res_b.to_dict()
    SimulationReportGenerator.save_json(dict_b, os.path.join(results_dir, "scenario_b.json"))
    print(f"  -> Done! Utilization: {dict_b['agent_utilization']:.2%}, Safe: {dict_b['is_safe']}")

    # 3. Scenario C
    print("\n[3/6] Running Scenario C (High Answer Rate: 70%, 180s talk time)...")
    config_c = create_scenario_c_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=300.0,
        num_agents=20,
        num_borrowers=300,
        seed=42,
    )
    res_c = await ScenarioRunner.run_scenario(config_c)
    dict_c = res_c.to_dict()
    SimulationReportGenerator.save_json(dict_c, os.path.join(results_dir, "scenario_c.json"))
    print(f"  -> Done! Utilization: {dict_c['agent_utilization']:.2%}, Safe: {dict_c['is_safe']}")

    # 4. Scenario D
    print("\n[4/6] Running Scenario D (Dynamic Conditions, Drops & Outages)...")
    config_d = create_scenario_d_config(
        dialing_mode=DialingMode.PREDICTIVE,
        duration_seconds=360.0,
        num_agents=20,
        num_borrowers=400,
        seed=42,
    )
    res_d = await ScenarioRunner.run_scenario(config_d)
    dict_d = res_d.to_dict()
    SimulationReportGenerator.save_json(dict_d, os.path.join(results_dir, "scenario_d.json"))
    print(f"  -> Done! Utilization: {dict_d['agent_utilization']:.2%}, Safe: {dict_d['is_safe']}")

    # 5. Progressive vs Predictive Mode Comparison
    print("\n[5/6] Running Progressive vs Predictive Comparison...")
    comp_results = await ScenarioRunner.run_mode_comparison(
        create_scenario_b_config,
        duration_seconds=300.0,
        num_agents=20,
        num_borrowers=300,
        seed=42,
    )
    SimulationReportGenerator.save_json(comp_results, os.path.join(results_dir, "progressive_vs_predictive.json"))
    print(f"  -> Done! Prog Util: {comp_results['progressive']['agent_utilization']:.2%}, Pred Util: {comp_results['predictive']['agent_utilization']:.2%}")

    # 6. Load Benchmarks
    print("\n[6/6] Running Load Benchmarks (100, 1000, 10000 agents)...")
    bench_results = await LoadBenchmarkRunner.run_all_benchmarks()
    SimulationReportGenerator.save_json(bench_results, os.path.join(results_dir, "load_benchmark.json"))
    print(f"  -> Done! 100 Agents Throughput: {bench_results['scale_100']['event_throughput_events_per_sec']} evt/s, 1000 Agents Throughput: {bench_results['scale_1000']['event_throughput_events_per_sec']} evt/s")

    print("\n" + "=" * 60)
    print("All Milestone 7 Artifacts Generated Successfully in simulation/results/")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
