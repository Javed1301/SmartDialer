# DAY 1 — GitHub, Repository Foundation & Production Readiness

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 11.5 hours  
> **Git Tag Target:** `v0.1.0-foundation`

---

## 1. Objective

Turn the existing SmartDialer codebase from a local, unversioned prototype into a clean, packaged, GitHub-hosted, secured, and runnable backend with **both** an API server and an independent continuous background worker (wiring the already-written `OutboxDispatcherService` and adding a campaign scheduler).

---

## 2. Starting State

- Not a Git repository; 14 milestone/report markdown files sit at root.
- No `pyproject.toml`; `import smartdialer` fails outside `pytest`.
- `requirements.txt` omits installed `redis`, `scikit-learn`, `numpy`, `pandas`, and uses loose old pins.
- `smartdialer.db` (4,096 bytes) has 0 tables.
- `OutboxDispatcherService` (`src/smartdialer/infrastructure/workers/outbox_dispatcher.py`, 509 lines) exists but has no `start()`/`stop()` daemon loop and is never started by `app.py`.
- `overdial_multiplier` in `DialerRunRequest` is silently ignored by `run_dialer_cycle()`.
- No auth/RBAC, raw borrower PII exposed by `/api/borrowers`, `allow_origins=["*"]` + `allow_credentials=True`, `/health/ready` lacks a DB probe.
- `console.html` has 6 verified data-binding/UI bugs (temporarily patched or marked legacy until Day 5 React replacement).
- 3 scratch scripts sit in `src/smartdialer/simulation/`.
- Baseline test suite: **323 passed, 0 failed** (non-PG).

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 1.1 | **Initialize Git, archive clutter & create GitHub repo.** Run `git init -b main`, create MIT `LICENSE`, move 14 root `MILESTONE_*.md` / `POSTGRESQL_LIVE_VERIFICATION_REPORT.md` / `OPERATOR_CONSOLE_PLAN.md` into `docs/archive/`, remove `det_check.py`, `det_trace_check.py`, `tmp_verify_determinism.py`, delete empty `smartdialer.db` (re-create cleanly via Alembic), update `.gitignore` (ignore `.env`, `*.db`, `node_modules/`, `frontend/dist/`, `*.joblib` if not committed, `__pycache__/`). Push baseline commit to public GitHub repo `smartdialer-ai`. | 1.0h | — |
| 1.2 | **Python packaging & dependency pinning.** Create `pyproject.toml` (`src` layout, editable install `pip install -e .`, ruff/pytest config). Sync `requirements.txt` with exact compatible versions (including `redis`, `scikit-learn`, `numpy`, `pandas`, `pyjwt`, `passlib`/`argon2` or stdlib `hmac`+`hashlib` API keys, `prometheus-client`, `structlog`). Split dev tools into `requirements-dev.txt`. Verify `uvicorn smartdialer.main:app` works directly without `PYTHONPATH`. | 1.0h | 1.1 |
| 1.3 | **Centralized config & structured logging.** Create `src/smartdialer/core/config.py` (`pydantic-settings` `Settings`) covering DB, Redis, Auth secrets, CORS origins, webhook secrets (fail-fast in `APP_ENV=production` if default secrets used), worker intervals, LLM/LangFuse/Slack placeholders. Create `src/smartdialer/core/logging.py` with structured JSON logs + correlation ID contextvar and PII scrubbing filter. | 1.25h | 1.2 |
| 1.4 | **Auth, RBAC, CORS hardening & PII masking.** Create `src/smartdialer/core/security.py`: lightweight JWT bearer + API-key auth supporting roles (`admin`, `supervisor`, `viewer`), with dev/demo login endpoint (`POST /api/auth/token`) backed by env-configured seeded credentials (no hardcoded prod passwords). Apply auth dependencies to mutating/admin routes (`/api/campaigns`, `/api/dialer/run`, `/api/agents`, `/api/borrowers`, `/api/approvals` later) and read routes; keep `/health`, `/health/ready`, `/metrics`, and HMAC-authenticated `/api/providers/*/events` working properly. Tighten CORS to `settings.cors_origins`. Mask `name` & `phone_number` in `BorrowerResponse` (e.g., `J*** D***`, `***-***-4321`) unless explicit admin unmask flag is requested & audited. Remove plain `Bearer <secret>` / raw secret fallback in `mock_provider_a.py` and `mock_provider_b.py` when `APP_ENV=production`. | 2.0h | 1.3 |
| 1.5 | **Fix existing API bugs & add `GET /api/calls`.** Wire `request.overdial_multiplier` safely in `src/smartdialer/api/routers/dialer.py` (passes into `PredictivePacingEngine` cap, **still strictly clamped by `SafetyController`**). Add paginated `GET /api/calls` and `GET /api/calls/{call_id}` (with masked borrower summary + status filter + campaign filter) for Day 5 Live Call Activity view. Upgrade `/health/ready` to run actual `SELECT 1` DB check + return status `503` if DB unreachable. Fix `prometheus-client` baseline counters in `src/smartdialer/metrics/` and mount `GET /metrics`. | 1.5h | 1.3 |
| 1.6 | **Wire `OutboxDispatcherService` daemon loop & build `worker.py`.** Add clean `start(interval_seconds)` / `stop()` background loop methods to `OutboxDispatcherService` in `src/smartdialer/infrastructure/workers/outbox_dispatcher.py` (graceful shutdown, exponential backoff, exception isolation, Prometheus counters). Create `src/smartdialer/infrastructure/workers/campaign_scheduler.py` (runs active campaigns on a configurable tick, default **disabled in API tests** and toggleable via `ENABLE_CAMPAIGN_SCHEDULER=true`, always flowing through `PacingEngine -> SafetyController -> CallAllocator`). Create standalone `src/smartdialer/worker.py` running: Outbox Dispatcher + Recovery Service + Campaign Scheduler (+ placeholder hook for Day 4 agent sweep). Update `app.py` lifespan so embedded background services are controlled by `RUN_WORKERS_IN_API` (default `false` in prod/Compose, optional `true` for single-process local runs). | 2.25h | 1.3, 1.5 |
| 1.7 | **Fix critical bugs in existing `console.html` (safety stopgap until Day 5) & seed script.** Patch the 6 verified bugs in `src/smartdialer/api/templates/console.html` (`RESERVED`/`CONNECTED` statuses, `latency_ms`, `call_status`, signed delta formatting, real invariant pass/fail badge, DB status updated from `/health/ready`, preserve selected campaign on pause, respect paused state in `finally`). Create idempotent `scripts/seed_demo.py` to populate sample campaigns, agents (mixed states), masked borrowers, and initial telemetry. Run `alembic upgrade head` on fresh `smartdialer.db`. | 1.25h | 1.4, 1.5 |
| 1.8 | **Unit/API tests & documentation hygiene.** Update existing API tests to authenticate cleanly (test fixture helper), add new tests for RBAC (`401`/`403`), PII masking, `overdial_multiplier` clamping, `GET /api/calls`, `/health/ready` DB failure (`503`), `OutboxDispatcherService` loop, and `campaign_scheduler`. Update `README.md` run command (`uvicorn smartdialer.main:app`) and fix schema examples. | 1.25h | 1.4, 1.5, 1.6 |

---

## 4. Files and Directories

**Modified:**
- `.gitignore`, `.env.example`, `requirements.txt`, `README.md`
- `src/smartdialer/api/app.py`, `src/smartdialer/api/dependencies.py`
- `src/smartdialer/api/routers/{dialer,borrowers,campaigns,agents,webhooks}.py`
- `src/smartdialer/api/schemas/borrower.py`, `src/smartdialer/api/templates/console.html`
- `src/smartdialer/infrastructure/workers/outbox_dispatcher.py`
- `src/smartdialer/infrastructure/providers/{mock_provider_a,mock_provider_b}.py`
- `tests/api/{test_api_endpoints,test_console_api,test_supervision_api}.py`

**Created:**
- `pyproject.toml`, `requirements-dev.txt`, `LICENSE`
- `src/smartdialer/core/{__init__,config,logging,security}.py`
- `src/smartdialer/metrics/registry.py`
- `src/smartdialer/api/routers/{auth,calls}.py`, `src/smartdialer/api/schemas/{auth,call}.py`
- `src/smartdialer/infrastructure/workers/campaign_scheduler.py`
- `src/smartdialer/worker.py`
- `scripts/seed_demo.py`
- `tests/unit/test_security_and_pii.py`, `tests/unit/test_outbox_and_scheduler_loops.py`, `tests/api/test_auth_and_calls_api.py`
- `docs/archive/` (moved 14 root report files)

**Deleted:**
- `src/smartdialer/simulation/{det_check,det_trace_check,tmp_verify_determinism}.py`
- Empty `smartdialer.db` (regenerated by `alembic upgrade head`)

---

## 5. Technology & Dependencies

- `pydantic-settings>=2.2.1` (already installed: `2.16.3`)
- `pyjwt>=2.8.0` (add for JWT bearer auth; uses standard HS256 secret from env)
- `prometheus-client>=0.20.0` (add for `/metrics`)
- `structlog>=24.1.0` (optional — or stdlib JSON formatter to keep deps minimal)
- `ruff>=0.6.0` (dev lint/format)

---

## 6. Dependencies

- `1.1 → 1.2 → 1.3` must complete strictly in order.
- `1.4` (auth/PII) and `1.5` (API bugs + `/api/calls` + `/health/ready`) can run in parallel after `1.3`.
- `1.6` (worker + outbox loop + scheduler) depends on `1.3` and `1.5`.
- `1.8` updates existing API test fixtures to pass auth tokens and verifies zero regressions.

---

## 7. Testing Strategy

- `pip install -e .` then `python -c "import smartdialer.main; print('OK')"` from outside `pytest`.
- `alembic upgrade head` against fresh SQLite file + `python scripts/seed_demo.py` twice (idempotency check).
- Run `python -m pytest tests/unit tests/concurrency tests/api -v` — verify all existing + new auth/PII/calls/worker tests pass.
- Verify `POST /api/dialer/run` with no token → `401`, viewer token → `403`, admin/supervisor token → `200`.
- Verify `GET /api/borrowers` returns masked phone/name.
- Verify `python -m smartdialer.worker` starts cleanly, drains a queued outbox event via `MockProviderA`, and shuts down cleanly on SIGINT/SIGTERM.
- Verify `/metrics` exposes `smartdialer_*` counters/histograms.

---

## 8. Acceptance Criteria

- [ ] Clean public GitHub repository initialized with archived historical reports and zero scratch scripts.
- [ ] `uvicorn smartdialer.main:app` runs directly after `pip install -e .` with zero `PYTHONPATH` hacks.
- [ ] All mutating/admin API endpoints require valid auth token & role; `GET /api/borrowers` masks PII.
- [ ] `OutboxDispatcherService` runs continuously in `src/smartdialer/worker.py` and dispatches queued calls end-to-end.
- [ ] `overdial_multiplier` is wired and strictly clamped by `SafetyController` (proven by unit test).
- [ ] `GET /api/calls` returns paginated live call activity.
- [ ] `/health/ready` runs `SELECT 1` and returns `503` on DB failure.
- [ ] All 6 existing `console.html` bugs resolved.
- [ ] Full non-PG test suite green (≥ 340 passing tests, 0 failures).

---

## 9. Expected Deliverables

- GitHub repo `smartdialer-ai` with tag `v0.1.0-foundation`.
- Working `api` (`uvicorn smartdialer.main:app`) + `worker` (`python -m smartdialer.worker`).
- Initialized local DB + `scripts/seed_demo.py`.
- Updated `README.md` quickstart & accurate API contract docs.

---

## 10. Risks & Contingency

- **Risk:** Adding auth breaks 20+ existing API tests → *Mitigation:* Create one reusable `auth_headers` fixture in `tests/conftest.py` and apply cleanly.
- **Risk:** `worker.py` competes with SQLite write locks during local dev → *Mitigation:* Keep SQLite WAL + `busy_timeout=30000` (already configured in `database.py`), and move primary dev runtime to PostgreSQL 16 via Docker Compose on Day 2.
- **Contingency if behind >2h:** Defer `console.html` polish (it gets replaced by React on Day 5 anyway!) — only fix the 2 most misleading bugs (`ENGAGED` & `+-38.44%`).

---

## 11. Git Checkpoints

1. `chore: initialize repository, archive milestone reports, remove scratch scripts`
2. `build: add pyproject.toml, pin requirements, centralize config and logging`
3. `feat(security): add JWT/API-key RBAC, CORS hardening, and borrower PII masking`
4. `feat(api): wire overdial_multiplier, add /api/calls, real DB readiness probe, /metrics`
5. `feat(worker): add standalone worker with outbox dispatcher and campaign scheduler`
6. `fix(console): fix status/latency/delta/state bugs and add seed_demo script`
7. `test: add auth, PII, calls, and worker lifecycle tests` → tag **`v0.1.0-foundation`**
