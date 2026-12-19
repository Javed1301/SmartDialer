"""Local Docker benchmark: PostgreSQL vs Redis presence (100-10k), API concurrency, ML batch, and LangGraph timing."""
import asyncio
import json
import os
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from smartdialer.agentic.llm_client import build_deterministic_report
from smartdialer.domain.enums import AgentStatus, CampaignStatus, DialingMode
from smartdialer.domain.models import Agent, Base, Campaign
from smartdialer.infrastructure.redis import AgentPresenceStore, RedisClientManager
from smartdialer.ml import AnswerProbabilityPredictor, CallAttemptFeatures

POSTGRES_URL = os.getenv(
    "POSTGRES_TEST_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test",
)
REDIS_URL = os.getenv("REDIS_TEST_URL", "redis://localhost:6379/15")


def _pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(p * (len(s) - 1)))))
    return round(s[idx], 3)


async def benchmark_presence_tiers() -> list[dict]:
    engine = create_async_engine(POSTGRES_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    redis_mgr = RedisClientManager(REDIS_URL, socket_timeout=2.0, socket_connect_timeout=2.0)
    await redis_mgr.client.flushdb()
    store = AgentPresenceStore(redis_mgr, key_prefix="bench")

    results = []
    now = datetime.now(timezone.utc)

    for tier in (100, 1000, 10000):
        async with sf() as session:
            camp = Campaign(
                name=f"Bench_{tier}",
                status=CampaignStatus.ACTIVE.value,
                dialing_mode=DialingMode.PREDICTIVE.value,
                max_concurrent_calls=tier,
                target_abandonment_rate=0.03,
                provider_name="mock_a",
                version=1,
            )
            session.add(camp)
            await session.flush()
            camp_id = camp.id

            agents = [
                Agent(
                    name=f"BenchA_{tier}_{i}",
                    campaign_id=camp_id,
                    status=AgentStatus.AVAILABLE.value if i % 5 != 0 else AgentStatus.PAUSED.value,
                    last_heartbeat_at=now,
                    version=1,
                )
                for i in range(tier)
            ]
            session.add_all(agents)
            await session.commit()

        # Populate Redis ZSET + SET via pipeline
        ts = now.timestamp()
        async with redis_mgr.client.pipeline(transaction=False) as pipe:
            for i in range(tier):
                member = str(i + 1)
                pipe.zadd(store._hb_key(camp_id), {member: ts})
                if i % 5 != 0:
                    pipe.sadd(store._avail_key(camp_id), member)
            await pipe.execute()

        # Measure 30 DB queries vs 30 Redis queries
        db_latencies: list[float] = []
        redis_latencies: list[float] = []
        for _ in range(30):
            t0 = time.perf_counter()
            async with sf() as session:
                await session.execute(
                    select(func.count(Agent.id)).where(
                        Agent.campaign_id == camp_id,
                        Agent.status == AgentStatus.AVAILABLE.value,
                        Agent.last_heartbeat_at >= now.replace(microsecond=0),
                    )
                )
            db_latencies.append((time.perf_counter() - t0) * 1000.0)

            t1 = time.perf_counter()
            await store.count_fresh_available(camp_id, heartbeat_timeout_seconds=45, now=now)
            redis_latencies.append((time.perf_counter() - t1) * 1000.0)

        results.append(
            {
                "agents": tier,
                "postgres_mean_ms": round(statistics.mean(db_latencies), 3),
                "postgres_p95_ms": _pct(db_latencies, 0.95),
                "postgres_p99_ms": _pct(db_latencies, 0.99),
                "redis_mean_ms": round(statistics.mean(redis_latencies), 3),
                "redis_p95_ms": _pct(redis_latencies, 0.95),
                "redis_p99_ms": _pct(redis_latencies, 0.99),
                "speedup_p95_x": round(_pct(db_latencies, 0.95) / max(0.001, _pct(redis_latencies, 0.95)), 2),
            }
        )

    await redis_mgr.client.flushdb()
    await redis_mgr.close()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()
    return results


def benchmark_ml_inference() -> dict:
    predictor = AnswerProbabilityPredictor(model_path="models/answer_prob_v1.joblib")
    feats = CallAttemptFeatures(
        hour_of_day=18,
        day_of_week=2,
        attempt_count=1,
        hours_since_last_attempt=0.0,
        prev_outcome="NONE",
        campaign_segment="early_delinquency",
        prior_campaign_answer_rate=0.35,
    )
    # Warm-up
    predictor.predict(feats, ewma_answer_rate=0.20)
    single_latencies = []
    for _ in range(100):
        res = predictor.predict(feats, ewma_answer_rate=0.20)
        single_latencies.append(res.latency_ms)

    batch_latencies = []
    for _ in range(30):
        t0 = time.perf_counter()
        for _ in range(100):
            predictor.predict(feats, ewma_answer_rate=0.20)
        batch_latencies.append((time.perf_counter() - t0) * 1000.0)

    return {
        "single_samples": 100,
        "single_mean_ms": round(statistics.mean(single_latencies), 3),
        "single_p95_ms": _pct(single_latencies, 0.95),
        "single_p99_ms": _pct(single_latencies, 0.99),
        "batch_100_samples": 30,
        "batch_100_mean_ms": round(statistics.mean(batch_latencies), 3),
        "batch_100_p95_ms": _pct(batch_latencies, 0.95),
    }


def benchmark_langgraph_deterministic() -> dict:
    telemetry = {
        "campaign_id": 1,
        "provider_health": {"overall_provider_health": "DEGRADED", "circuit_states": {"mock_a": "OPEN"}},
        "reconciliation": {"unresolved_count": 2, "quarantined_agents_count": 1, "cases": [{"call_id": 101}]},
        "ml_drift": {"drift_detected": False, "fallback_active": False},
    }
    latencies = []
    for _ in range(50):
        t0 = time.perf_counter()
        build_deterministic_report(telemetry)
        latencies.append((time.perf_counter() - t0) * 1000.0)
    return {
        "mode": "DETERMINISTIC_FALLBACK",
        "samples": 50,
        "mean_ms": round(statistics.mean(latencies), 4),
        "p95_ms": _pct(latencies, 0.95),
        "p99_ms": _pct(latencies, 0.99),
    }


async def benchmark_api_load(base_url: str = "http://127.0.0.1:8000") -> dict:
    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        # Authenticate as admin to get bearer token
        login = await client.post(
            "/api/auth/token",
            json={
                "username": os.getenv("ADMIN_USERNAME", "admin"),
                "password": os.getenv("ADMIN_PASSWORD", "change-me-admin"),
            },
        )
        headers = {}
        if login.status_code == 200:
            token = login.json().get("access_token")
            headers["Authorization"] = f"Bearer {token}"

        async def _probe(endpoint: str, method: str, concurrency: int, total_requests: int, json_body: dict | None = None) -> dict:
            sem = asyncio.Semaphore(concurrency)
            lats: list[float] = []
            statuses: dict[int, int] = {}

            async def _one() -> None:
                async with sem:
                    t0 = time.perf_counter()
                    if method == "POST":
                        r = await client.post(endpoint, headers=headers, json=json_body)
                    else:
                        r = await client.get(endpoint, headers=headers)
                    lats.append((time.perf_counter() - t0) * 1000.0)
                    statuses[r.status_code] = statuses.get(r.status_code, 0) + 1

            wall_t0 = time.perf_counter()
            await asyncio.gather(*(_one() for _ in range(total_requests)))
            wall_s = max(0.001, time.perf_counter() - wall_t0)
            ok_count = statuses.get(200, 0)
            rate_limited = statuses.get(429, 0)
            errors = total_requests - ok_count - rate_limited
            return {
                "endpoint": endpoint,
                "method": method,
                "concurrency": concurrency,
                "total_requests": total_requests,
                "rps": round(total_requests / wall_s, 2),
                "p50_ms": _pct(lats, 0.50),
                "p95_ms": _pct(lats, 0.95),
                "p99_ms": _pct(lats, 0.99),
                "status_200": ok_count,
                "status_429_rate_limited": rate_limited,
                "other_error_count": errors,
                "status_breakdown": statuses,
            }

        results = []
        for conc in (10, 25, 50):
            results.append(await _probe("/health", "GET", conc, conc * 4))
            results.append(await _probe("/api/dialer/status", "GET", conc, conc * 4))
        results.append(await _probe("/api/dialer/run", "POST", 15, 30, json_body={"campaign_id": 1}))
        return {"base_url": base_url, "auth_ok": login.status_code == 200, "runs": results}


async def main() -> None:
    presence = await benchmark_presence_tiers()
    ml_perf = benchmark_ml_inference()
    langgraph_perf = benchmark_langgraph_deterministic()
    api_load = await benchmark_api_load()
    payload = {
        "environment": "local_docker_postgres16_redis7_on_windows_host",
        "disclaimer": "Local benchmark measurements (not a production SLA).",
        "presence_lookup_db_vs_redis": presence,
        "ml_inference_ms": ml_perf,
        "langgraph_deterministic_ms": langgraph_perf,
        "api_concurrent_load": api_load,
    }
    out = Path("simulation/results/day6_benchmarks.json")
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
