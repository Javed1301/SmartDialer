"""Local Docker benchmark: PostgreSQL agent scan vs Redis ZSET presence + ML inference latency."""
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import statistics
import time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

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

    for tier in (100, 1000, 5000):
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
                "redis_mean_ms": round(statistics.mean(redis_latencies), 3),
                "redis_p95_ms": _pct(redis_latencies, 0.95),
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
    latencies = []
    for _ in range(100):
        res = predictor.predict(feats, ewma_answer_rate=0.20)
        latencies.append(res.latency_ms)
    return {
        "samples": 100,
        "mean_ms": round(statistics.mean(latencies), 3),
        "p95_ms": _pct(latencies, 0.95),
    }


async def main() -> None:
    presence = await benchmark_presence_tiers()
    ml_perf = benchmark_ml_inference()
    payload = {
        "environment": "local_docker_postgres16_redis7_on_windows_host",
        "disclaimer": "Local benchmark measurements (not a production SLA).",
        "presence_lookup_db_vs_redis": presence,
        "ml_single_inference_ms": ml_perf,
    }
    out = Path("simulation/results/day6_benchmarks.json")
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
