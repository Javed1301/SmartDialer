# Final Day-7 Acceptance Checklist (Definition of Done)

> **Rule:** Check off an item **only** when the listed objective verification command or artifact confirms it works. No partial credit.

---

## 1. Repository, Packaging & Code Hygiene
- [ ] **Public GitHub repository (`smartdialer-ai`)** — *Verify:* Incognito browser loads repo URL, clean commit history & tags `v0.1.0`..`v1.0.0`.
- [ ] **Clean repo layout** — *Verify:* 14 historical reports moved to `docs/archive/`; 3 scratch scripts deleted; zero `.env` or `*.db` tracked (`git ls-files`).
- [ ] **MIT License & complete `.env.example`** — *Verify:* Files present at root with zero real secrets.
- [ ] **Clean Python packaging (`pyproject.toml`)** — *Verify:* `pip install -e . && python -c "import smartdialer.main"` succeeds outside `pytest`.
- [ ] **Lint clean** — *Verify:* `ruff check src tests scripts` exits `0`.

## 2. Backend, Security & Worker Runtime
- [ ] **Authentication & RBAC** — *Verify:* `POST /api/dialer/run` returns `401` (no token), `403` (`viewer`), `200` (`supervisor`/`admin`).
- [ ] **CORS hardened & PII masked** — *Verify:* No wildcard `*` with credentials in prod config; `GET /api/borrowers` returns masked `name` and `phone_number`.
- [ ] **Production webhook verification** — *Verify:* No plain `Bearer <secret>` fallback when `APP_ENV=production`; HMAC+timestamp enforced.
- [ ] **Independent API & Worker processes** — *Verify:* `api` runs FastAPI; `worker` runs `OutboxDispatcherService` + `RecoveryService` + `CampaignScheduler` + optional agent sweep.
- [ ] **Transactional outbox processing live** — *Verify:* `POST /api/dialer/run` creates outbox row; separate `worker` drains it via `MockProviderA/B`.
- [ ] **`overdial_multiplier` wired & safely clamped** — *Verify:* Unit test confirms extreme value cannot bypass `SafetyController`.
- [ ] **Live call activity endpoint (`GET /api/calls`)** — *Verify:* Paginated, filtered, masked borrower summary.
- [ ] **Real `/health/ready` & Prometheus `/metrics`** — *Verify:* DB down → `503`; Redis down → `200` (`DEGRADED`); `/metrics` exposes `smartdialer_*`.

## 3. Data & Infrastructure
- [ ] **PostgreSQL 16 + Alembic `0001..0006`** — *Verify:* `alembic upgrade head` & live `tests/integration/` PG suite pass (`0` failed).
- [ ] **Redis 7 integration** — *Verify:* Heartbeat `ZSET` freshness, rate limiting (`429`), cache hit/miss, and graceful degradation test pass live.
- [ ] **Multi-stage Docker & Docker Compose** — *Verify:* Clean `docker compose up --build` starts healthy `postgres`, `redis`, `migrate`, `api`, `worker`, `frontend`.

## 4. Machine Learning (Paradigm #2)
- [ ] **Reproducible synthetic dataset & training script** — *Verify:* `python scripts/train_ml_model.py` produces artifact + metadata (`is_synthetic: true`).
- [ ] **Offline evaluation report (`docs/ML_EVALUATION.md`)** — *Verify:* Compares calibrated `LogisticRegression` vs `HistGradientBoostingClassifier` with ROC-AUC, Brier, ECE, Precision/Recall.
- [ ] **Integrated with `PredictivePacingEngine` + EWMA fallback** — *Verify:* Missing/corrupt/drifted model triggers `EWMA_FALLBACK` with reason; `ml_predictions` logs predictions + resolved `actual_answered`.
- [ ] **ML safety non-bypassability** — *Verify:* `pytest tests/ml/test_ml_safety_non_bypass.py` passes.

## 5. Agentic AI, Observability & HITL (Paradigm #3)
- [ ] **Real LangGraph `StateGraph` workflow** — *Verify:* Conditional tool loop (`max_steps` cap), risk routing, read-only tools, persistent checkpoint memory.
- [ ] **OpenAI & Anthropic support + deterministic fallback** — *Verify:* Works with no API key, bad key, or timeout without crashing.
- [ ] **LangFuse observability** — *Verify:* `langfuse_tracer.py` records traces/spans/tokens/latency/feedback when configured; gracefully no-ops when unset. Live trace screenshot captured if keys provided.
- [ ] **Automated golden-scenario evaluations** — *Verify:* `python scripts/run_agent_evals.py` passes 18 scenarios (`0%` hallucinated call IDs, `0%` PII leak, `100%` guardrail & zero-bypass).
- [ ] **Persistent HITL approval queue + optional Slack webhook** — *Verify:* `POST /api/approvals/{id}/approve|reject` updates audit trail atomically (`409` on double-decide), sends LangFuse feedback, Slack no-ops safely when unset.
- [ ] **5 existing deterministic `ISupervisoryAgent` classes preserved** — *Verify:* `pytest tests/unit/test_supervisory_non_bypassability.py` passes.

## 6. React + TypeScript Frontend
- [ ] **TypeScript build & tests green** — *Verify:* `cd frontend && npx tsc --noEmit && npm test -- --run && npm run build` exits `0`.
- [ ] **All 10 dashboard views functional on real API data** — *Verify:* Overview, Campaigns, Live Calls, Agent Availability (`RESERVED`/`CONNECTED`/`AGENT_OCCUPANCY_UNKNOWN`), Provider Health (`latency_ms`), Safety Controller (`call_status`), ML Insights (*SYNTHETIC* badge + calibration + drift), AI Investigations (LangFuse link), Human Approval Queue, Benchmarks (signed deltas + real invariant pass/fail).

## 7. Testing, CI/CD, Deployment & Storytelling
- [ ] **All test suites green** — *Verify:* Unit, Concurrency, API, Simulation, PG Integration, Redis Integration, E2E, Degradation, ML, Evals, Frontend — exact counts recorded in `docs/VERIFICATION_REPORT.md`.
- [ ] **Before/after Redis vs DB benchmark documented** — *Verify:* `simulation/results/day6_benchmarks.json` + labeled local results in `docs/SIMULATION_AND_BENCHMARKS.md`.
- [ ] **GitHub Actions CI green on `main`** — *Verify:* Badge green across lint/unit/evals, PG+Redis integration, frontend, Docker build.
- [ ] **Public deployment & live demo URL** — *Verify:* Incognito browser accesses public HTTPS frontend, signs in with demo `viewer` (read-only), `/health/ready` green.
- [ ] **Complete documentation & screenshots** — *Verify:* `README.md`, `WHAT_BROKE.md`, `docs/ARCHITECTURE.md`, `docs/ADR.md`, `docs/ML_EVALUATION.md`, `docs/AGENT_ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/screenshots/*.png`.
- [ ] **Release tagged** — *Verify:* GitHub Release **`v1.0.0`** published with demo URL & concise summary.
