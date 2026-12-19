"""Operator Console and Simulation Benchmark router."""
import json
import logging
import os
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, JSONResponse

from smartdialer.api.dependencies import get_redis_cache
from smartdialer.infrastructure.redis import RedisCache

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Operator Console"])

# Safe paths relative to current file
ROUTER_DIR = os.path.dirname(os.path.abspath(__file__))
API_DIR = os.path.dirname(ROUTER_DIR)
TEMPLATES_DIR = os.path.join(API_DIR, "templates")
CONSOLE_HTML_PATH = os.path.join(TEMPLATES_DIR, "console.html")

# Project root: 4 levels up from router (routers -> api -> smartdialer -> src -> root)
PROJECT_ROOT = os.path.abspath(os.path.join(ROUTER_DIR, "..", "..", "..", ".."))
SIMULATION_RESULTS_DIR = os.path.join(PROJECT_ROOT, "simulation", "results")

ALLOWED_BENCHMARKS = {
    "scenario_a": "scenario_a.json",
    "scenario_b": "scenario_b.json",
    "scenario_c": "scenario_c.json",
    "scenario_d": "scenario_d.json",
    "progressive_vs_predictive": "progressive_vs_predictive.json",
    "load_benchmark": "load_benchmark.json",
}

BENCHMARK_METADATA = [
    {
        "id": "scenario_a",
        "title": "Scenario A: Low Answer Rate (20%)",
        "description": "300s run with 20% borrower answer rate and 120s average talk time.",
        "file": "scenario_a.json",
    },
    {
        "id": "scenario_b",
        "title": "Scenario B: Medium Answer Rate (50%)",
        "description": "300s run with 50% borrower answer rate and 90s average talk time.",
        "file": "scenario_b.json",
    },
    {
        "id": "scenario_c",
        "title": "Scenario C: High Answer Rate (70%)",
        "description": "300s run with 70% borrower answer rate and 180s average talk time.",
        "file": "scenario_c.json",
    },
    {
        "id": "scenario_d",
        "title": "Scenario D: Dynamic Degraded Conditions",
        "description": "360s stress run with agent drops (50%) and simulated carrier outages.",
        "file": "scenario_d.json",
    },
    {
        "id": "progressive_vs_predictive",
        "title": "Progressive vs Predictive Mode Comparison",
        "description": "Side-by-side run under identical seeds and workloads proving zero orphan calls.",
        "file": "progressive_vs_predictive.json",
    },
    {
        "id": "load_benchmark",
        "title": "Scalability Benchmark (100, 1k, 10k Agents)",
        "description": "Synthetic load benchmark evaluating throughput and latency bottlenecks.",
        "file": "load_benchmark.json",
    },
]


@router.get(
    "/console",
    response_class=HTMLResponse,
    summary="SmartDialer Operator Console",
    description="Interactive, lightweight operator console for demonstrating SmartDialer.",
)
async def get_operator_console() -> HTMLResponse:
    """Serve the single-page Operator Console HTML interface."""
    if not os.path.exists(CONSOLE_HTML_PATH):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Operator console template not found on server.",
        )

    try:
        with open(CONSOLE_HTML_PATH, "r", encoding="utf-8") as f:
            html_content = f.read()
    except Exception as exc:
        logger.error("Failed to read console template: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load operator console template.",
        )

    return HTMLResponse(
        content=html_content,
        status_code=status.HTTP_200_OK,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@router.get(
    "/api/simulation/benchmarks",
    summary="List precomputed simulation benchmarks",
    description="Returns metadata for all precomputed simulation scenarios and benchmarks.",
)
async def list_simulation_benchmarks() -> Dict[str, Any]:
    """List available precomputed benchmark datasets."""
    return {
        "status": "SUCCESS",
        "is_precomputed_simulation": True,
        "note": "These artifacts represent offline, discrete-event simulated benchmark results and must not be confused with live operational telemetry.",
        "benchmarks": BENCHMARK_METADATA,
    }


@router.get(
    "/api/simulation/benchmarks/{benchmark_id}",
    summary="Get precomputed simulation benchmark results",
    description="Retrieves precomputed JSON benchmark artifact for a scenario.",
)
async def get_simulation_benchmark(
    benchmark_id: str,
    cache: RedisCache = Depends(get_redis_cache),
) -> Dict[str, Any]:
    """Retrieve precomputed simulation results by benchmark ID (short-TTL Redis cached)."""
    if benchmark_id not in ALLOWED_BENCHMARKS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown benchmark '{benchmark_id}'. Allowed: {list(ALLOWED_BENCHMARKS.keys())}",
        )

    cache_key = f"sim_benchmark:{benchmark_id}"
    cached = await cache.get_json(cache_key, namespace="simulation")
    if cached is not None:
        return cached

    filename = ALLOWED_BENCHMARKS[benchmark_id]
    filepath = os.path.join(SIMULATION_RESULTS_DIR, filename)

    if not os.path.exists(filepath):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Benchmark results artifact '{filename}' not found on server.",
        )

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        logger.error("Error reading simulation result '%s': %s", filename, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to read benchmark artifact '{filename}'.",
        )

    payload = {
        "benchmark_id": benchmark_id,
        "filename": filename,
        "is_precomputed_simulation": True,
        "disclaimer": "PRECOMPUTED SYNTHETIC SIMULATION BENCHMARK — SEPARATE FROM LIVE CALL ENGINE",
        "results": data,
    }
    await cache.set_json(cache_key, payload, ttl_seconds=60)
    return payload
