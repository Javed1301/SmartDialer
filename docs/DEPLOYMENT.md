# SmartDialer Deployment Runbook

SmartDialer is designed to run identically across **local Docker Compose** and **Railway** (managed PostgreSQL 16 + Redis 7 + separate API, Worker, and React/Nginx Frontend services).

---

## 1. Local Docker Compose (Quickstart)

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api python scripts/seed_demo.py
```

- **Frontend Console:** `http://localhost:3000`
- **Backend API & Swagger:** `http://localhost:8000/docs`
- **Health & Readiness:** `http://localhost:8000/health` and `http://localhost:8000/health/ready`

### Production-Mode Compose Override
To test production secret enforcement locally (`APP_ENV=production`, `validate_production_secrets()` fail-fast):

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

---

## 2. Railway Cloud Deployment (Recommended Production Topology)

### Provisioned Services
1. **Managed PostgreSQL 16** (Railway Postgres plugin)
2. **Managed Redis 7** (Railway Redis plugin)
3. **`api` Service** (Root `Dockerfile`)
   - **Start Command:** `python -m alembic upgrade head && uvicorn smartdialer.api.app:app --host 0.0.0.0 --port $PORT`
   - **Healthcheck Path:** `/health/ready`
4. **`worker` Service** (Root `Dockerfile`)
   - **Start Command:** `python -m smartdialer.worker`
5. **`frontend` Service** (`frontend/Dockerfile`)
   - **Build Arg / Env:** `VITE_API_BASE_URL=https://<your-api-service>.up.railway.app`

### Required Production Environment Variables (`api` & `worker`)

| Variable | Example / Source | Notes |
| :--- | :--- | :--- |
| `APP_ENV` | `production` | Enables fail-fast `validate_production_secrets()` |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | Normalized automatically to `postgresql+asyncpg://` if `postgresql://` is supplied |
| `REDIS_URL` | `${{Redis.REDIS_URL}}` | Enables Redis agent presence, rate limiting & caching |
| `RUN_WORKERS_IN_API` | `false` | Keeps outbox/recovery isolated in the `worker` service |
| `JWT_SECRET` | `openssl rand -hex 32` | Minimum 32 chars; dev default is rejected in production |
| `ADMIN_PASSWORD` / `SUPERVISOR_PASSWORD` / `VIEWER_PASSWORD` | Strong unique passwords | Dev defaults (`change-me-*`) are rejected in production |
| `WEBHOOK_SECRET_MOCK_A` / `WEBHOOK_SECRET_MOCK_B` | `openssl rand -hex 24` | HMAC-SHA256 webhook verification |
| `CORS_ORIGINS` | `https://<frontend>.up.railway.app` | Wildcard `*` is rejected in production |
| `LLM_PROVIDER` | `gemini` \| `openai` \| `anthropic` \| `deterministic` | Optional; degrades safely to `deterministic` if key is unset |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | From LangFuse Cloud | Optional; no-op tracer if unset |
| `SLACK_WEBHOOK_URL` | `https://hooks.slack.com/services/...` | Optional; non-fatal if unreachable |

### Initial Demo Seeding (One-Time, Idempotent)
```bash
railway run --service api python scripts/seed_demo.py
```

---

## 3. Verification & Rollback Procedure

### Post-Deploy Smoke Checks
1. `GET /health` returns `200 {"status": "ok"}`.
2. `GET /health/ready` returns `200` with `"database": "ok"` and `"redis": "ok"`.
3. `GET /metrics` returns Prometheus counters/histograms.
4. Open the HTTPS frontend URL, verify zero CORS/console errors, log in as `viewer` (verify mutations return `403`), and log in as `supervisor` to verify controlled dialer cycle + ML prediction + LangGraph investigation + HITL approval.

### Rollback Procedure
- **Application Rollback:** Redeploy the previous healthy Railway deployment snapshot (`v0.6.1-verified` / `v1.0.0`).
- **Database Rollback:** Run `python -m alembic downgrade -1` only if a schema migration must be reverted; all migrations (`0001`–`0006`) are additive and backward-compatible with read paths.
