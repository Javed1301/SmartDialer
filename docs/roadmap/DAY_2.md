# DAY 2 — Redis 7, Docker, Docker Compose & Live Infrastructure

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 10.5 hours  
> **Git Tag Target:** `v0.2.0-infra`

---

## 1. Objective

Containerize the entire backend (`api` + `worker` + `postgres:16` + `redis:7`) with multi-stage Docker builds, implement **real, high-value Redis usage** (hot agent heartbeat/availability sorted set fixing the $O(N)$ bottleneck noted in `docs/SIMULATION_AND_BENCHMARKS.md`, distributed rate limiting, and short-TTL telemetry caching) with graceful degradation when Redis is down, and verify **all 15 existing PostgreSQL 16 integration tests** live.

---

## 2. Starting State

- Day 1 completed (`v0.1.0-foundation`): `pyproject.toml`, `core/config.py`, auth/RBAC, `api` + `worker` entrypoints, passing tests.
- `redis 7.4.0` is installed in Python, **zero** Redis code exists in `src/`.
- Docker Desktop daemon must be started on the host machine (was inaccessible inside sandbox).
- No `Dockerfile` or `docker-compose.yml` exists yet.

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 2.1 | **Redis client & health module.** Create `src/smartdialer/infrastructure/redis/client.py`: async `redis.asyncio` connection pool from `settings.redis_url`, startup probe, clean close on shutdown, `ping()` health check, circuit-style fast-fail timeout (`socket_timeout=0.5s`) so a Redis outage never hangs API requests. | 1.0h | Day 1 |
| 2.2 | **Hot agent heartbeat & availability sorted set (`AgentPresenceStore`).** Create `src/smartdialer/infrastructure/redis/agent_presence.py`: Redis `ZSET` keyed by `smartdialer:campaign:{id}:heartbeats` (score = UTC epoch, member = `agent_id`) + `SET` of currently `AVAILABLE` agent IDs. Update on `POST /api/agents/{id}/heartbeat` and status changes (`agents.py`). Provide `count_fresh_available(campaign_id, timeout_sec)` returning $O(\log N)$ counts **and falling back to PostgreSQL cleanly if Redis is unavailable**. **CRITICAL SAFETY INVARIANT:** `SafetyController` treats Redis as a performance hint/cache only during pacing — or cross-checks authoritative DB count before authorizing calls so stale Redis data can **never** cause an overdial! | 2.0h | 2.1 |
| 2.3 | **Redis-backed sliding-window rate limiter & short-TTL cache.** Create `src/smartdialer/infrastructure/redis/rate_limiter.py` (atomic Lua/pipeline counter for `POST /api/dialer/run` and `POST /api/providers/{name}/events`, returning `429 Too Many Requests` + `Retry-After` header; fail-open with warning log if Redis is down, **never weakening SafetyController**). Create `src/smartdialer/infrastructure/redis/cache.py` for short-TTL (3–5s) caching of heavy read-only endpoints (`/api/supervision/providers`, `/api/dialer/status`, `/api/simulation/benchmarks/*`). | 1.5h | 2.1 |
| 2.4 | **Wire Redis into `AppContainer`, `/health/ready` & metrics.** Register Redis client, `AgentPresenceStore`, cache, and rate limiter in `src/smartdialer/api/dependencies.py`. Update `/health/ready` to report `{database: "ok", redis: "ok" | "degraded"}` (returns `200` with `status: "DEGRADED"` when only Redis is down so dialing continues safely on Postgres, `503` when Postgres is down). Add Prometheus counters (`redis_hits_total`, `redis_misses_total`, `redis_errors_total`, `rate_limit_rejected_total`). | 1.0h | 2.2, 2.3 |
| 2.5 | **Multi-stage `Dockerfile` (Python 3.12) & `docker-compose.yml`.** Use `python:3.12-slim` (best wheel compatibility for Day 3/4 `langgraph` & `scikit-learn`) with builder + non-root runtime stage. Create `docker-compose.yml` with: `postgres:16-alpine` (healthcheck + named volume), `redis:7-alpine` (healthcheck + AOF), `migrate` one-shot container running `alembic upgrade head`, `api` (port `8000`, healthcheck), and `worker` (`python -m smartdialer.worker`, depends on `migrate` + healthy `postgres` & `redis`). Add `.dockerignore`. | 2.0h | 2.4 |
| 2.6 | **Live PostgreSQL 16 + Redis 7 integration verification.** Bring up `postgres` + `redis` via Docker Compose, run `alembic upgrade head` + `alembic downgrade base` + `alembic upgrade head` smoke test. Run **all 6 existing PostgreSQL integration test files** (`tests/integration/`). Write & run `tests/integration/test_redis_integration.py` covering: heartbeat `ZSET` freshness/expiry, rate limiter `429` enforcement, cache hit/miss/TTL, and **graceful degradation when Redis URL is unreachable** (proving `POST /api/dialer/run` and `SafetyController` still work correctly on Postgres alone). | 2.0h | 2.5 |
| 2.7 | **End-to-end Docker Compose smoke test.** Run `docker compose up --build -d`, seed demo data inside container, trigger `POST /api/dialer/run` via HTTP, watch `worker` drain the outbox and submit to `MockProviderA`, inspect logs, confirm `/health/ready` & `/metrics`. Update `docs/ADR.md` with ADR-011 (Redis advisory presence + PG authoritative safety) and ADR-012 (API/Worker process split). | 1.0h | 2.6 |

---

## 4. Files and Directories

**Created:**
- `Dockerfile`, `.dockerignore`, `docker-compose.yml`
- `src/smartdialer/infrastructure/redis/{__init__,client,agent_presence,rate_limiter,cache}.py`
- `tests/integration/test_redis_integration.py`
- `tests/unit/test_redis_degradation.py`

**Modified:**
- `src/smartdialer/api/dependencies.py`, `src/smartdialer/api/app.py`
- `src/smartdialer/api/routers/{agents,dialer,webhooks,supervision}.py`
- `src/smartdialer/metrics/registry.py`
- `src/smartdialer/core/config.py`, `.env.example`, `docs/ADR.md`

---

## 5. Technology & Dependencies

- `redis>=5.0.0` (installed locally as `7.4.0`; verify async compatibility with `redis:7-alpine` server)
- Docker images: `python:3.12-slim`, `postgres:16-alpine`, `redis:7-alpine`

---

## 6. Dependencies

- Requires Day 1 completed (`worker.py`, `core/config.py`, auth).
- Requires **Docker Desktop running** on host machine for tasks `2.5–2.7`.
- Redis integration (`2.1–2.4`) can be unit-tested with fakes before Docker starts, then validated live in `2.6`.

---

## 7. Testing Strategy

- `docker compose config` validates syntax.
- `alembic upgrade head && alembic downgrade -1 && alembic upgrade head` against live PostgreSQL 16.
- `$env:POSTGRES_TEST_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"; pytest tests/integration/ -v` (must pass **all 6 existing PG files + new Redis tests**).
- Stop Redis container (`docker compose stop redis`), hit `/health/ready` → confirms `redis: "degraded"`, run `POST /api/dialer/run` → succeeds safely using Postgres fallback.
- Restart Redis container (`docker compose start redis`), confirm automatic recovery with zero app restart.

---

## 8. Acceptance Criteria

- [ ] `docker compose up --build` starts healthy `postgres`, `redis`, `migrate`, `api`, and `worker`.
- [ ] All 6 existing PostgreSQL 16 integration test files pass live (0 failed, 0 skipped).
- [ ] Redis heartbeat `ZSET`, rate limiter (`429`), and cache pass live integration tests.
- [ ] Stopping Redis degrades gracefully without failing `/api/dialer/run` or weakening `SafetyController`.
- [ ] Live outbox dispatch verified across separate `api` and `worker` containers.

---

## 9. Expected Deliverables

- Working `Dockerfile` + `docker-compose.yml` (+ documented one-command boot).
- Redis subsystem under `src/smartdialer/infrastructure/redis/`.
- Green PG 16 + Redis 7 live integration suite.
- ADR-011 & ADR-012 appended to `docs/ADR.md`.

---

## 10. Risks & Contingency

- **Risk:** `redis-py 7.4.0` or `SQLAlchemy 2.1.9` behaves differently in `python:3.12-slim` fresh install → *Mitigation:* Pin exact tested versions in `requirements.txt` and build the Docker image early on Day 2 before adding more code.
- **Risk:** Redis stale presence causes over-optimistic pacing → *Mitigation:* `SafetyController` **always** queries authoritative PostgreSQL state before approving calls; Redis accelerates presence lookup for telemetry/pacing only.
- **Contingency:** If Docker Desktop isn't running/WSL2 glitches, allocate 30 min max to fix; otherwise keep writing Day 2 code and verify live containers once unblocked.

---

## 11. Git Checkpoints

1. `feat(redis): add async client, agent heartbeat presence ZSET, rate limiter, and cache`
2. `feat(api): wire Redis health/metrics and graceful Postgres fallback`
3. `build(docker): add multi-stage Dockerfile and docker-compose stack`
4. `test(integration): add Redis integration and degradation tests; verify live PG16` → tag **`v0.2.0-infra`**
