# DAY 7 — GitHub Actions CI/CD, Cloud Deployment, Observability & Portfolio Launch

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 10.5 hours  
> **Git Tag Target:** `v1.0.0`

---

## 1. Objective

Ship a **green GitHub Actions CI pipeline**, deploy the full SmartDialer stack publicly on **Railway** (PostgreSQL 16 + Redis 7 + FastAPI API + Background Worker + React/TypeScript Frontend) connected to **LangFuse Cloud**, run live production smoke tests, and polish the repository with screenshots, architecture docs, a crisp `README.md`, and an honest, Deriv`<ed>`-style **`WHAT_BROKE.md`** engineering post-mortem.

---

## 2. Starting State

- Day 6 completed (`v0.6.0-verified`): full E2E, chaos, PG/Redis, ML, eval, and frontend tests passing; real benchmarks documented.
- Accounts needed by user before starting tasks `7.3–7.5`:
  - GitHub account (already created on Day 1).
  - **Railway** account (recommended) — note usage-based billing (~$5–15/mo after trial credits).
  - **LangFuse Cloud** free Hobby account (optional but strongly recommended for live trace link!).
  - **OpenAI or Anthropic** API key (optional; deterministic fallback works if unset, though 1 live LLM trace is awesome for Deriv!).
  - **Slack** incoming webhook URL (optional).

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 7.1 | **GitHub Actions CI (`.github/workflows/ci.yml`).** Configure parallel jobs triggered on push/PR to `main`:<br>1. `backend-lint-and-unit`: Python 3.12, `pip install -e .[dev]`, `ruff check`, unit/concurrency/api/ml/evals tests + `python scripts/run_agent_evals.py`.<br>2. `backend-integration`: GitHub Actions `services:` for **`postgres:16-alpine`** and **`redis:7-alpine`**, run `alembic upgrade head`, run `tests/integration/` (PG + Redis + E2E + degradation).<br>3. `frontend`: Node 22, `npm ci`, `npx tsc --noEmit`, `npm test -- --run`, `npm run build`.<br>4. `docker-build`: build both `Dockerfile` and `frontend/Dockerfile` to guarantee Docker never silently regresses. | 1.5h | Day 6 |
| 7.2 | **Production hardening & deployment docs (`docs/DEPLOYMENT.md`).** Verify production env-var guards (fail-fast if `JWT_SECRET`, webhook secrets, or `DATABASE_URL` use dev defaults in `APP_ENV=production`), configure `docker-compose.prod.yml` overrides, document migration-before-boot pre-deploy command (`alembic upgrade head`), write `docs/DEPLOYMENT.md` covering Railway + local Docker Compose + rollback procedure. | 0.75h | 7.1 |
| 7.3 | **Provision Railway infrastructure & secrets.** Create Railway project with:<br>- Managed **PostgreSQL 16**<br>- Managed **Redis 7**<br>- **`api` service** (from root `Dockerfile`, start command: `alembic upgrade head && uvicorn smartdialer.main:app --host 0.0.0.0 --port $PORT`, healthcheck `/health/ready`)<br>- **`worker` service** (same repo/Dockerfile, start command: `python -m smartdialer.worker`)<br>- **`frontend` service** (from `frontend/Dockerfile`, configured with `VITE_API_BASE_URL` or Nginx proxy to private API URL).<br>Set all env secrets cleanly in Railway Variables (`APP_ENV=production`, `RUN_WORKERS_IN_API=false`, `JWT_SECRET`, demo login creds, `REDIS_URL`, `DATABASE_URL`, `CORS_ORIGINS`, `LLM_PROVIDER`, optional `ANTHROPIC_API_KEY`/`OPENAI_API_KEY`, `LANGFUSE_*`, `SLACK_WEBHOOK_URL`). | 2.0h | 7.2 |
| 7.4 | **Seed demo data & configure LangFuse / Slack.** Run `python scripts/seed_demo.py` (idempotent!) against Railway Postgres (via `railway run` or one-off shell) with synthetic campaigns, agents, masked borrowers, and sample call history. Configure LangFuse Cloud keys & verify live trace ingestion (+ optional Slack webhook test alert). | 1.0h | 7.3 |
| 7.5 | **Live public smoke tests & monitoring check.** Against the **actual public URL**:<br>- Verify HTTPS frontend loads all 10 views cleanly (no console/CORS errors).<br>- Verify `/health` (`200`), `/health/ready` (`database: ok`, `redis: ok`), `/metrics`.<br>- Log in as demo `viewer` (confirm read-only, `403` on mutations) and `supervisor`/`admin` (trigger 1 controlled dialer cycle, watch worker drain outbox, inspect live call + ML prediction row, trigger 1 LangGraph investigation, check LangFuse trace, approve/reject escalation).<br>- Set up basic uptime ping (UptimeRobot / BetterStack free tier on `/health`). | 1.25h | 7.4 |
| 7.6 | **Write `WHAT_BROKE.md` (Deriv`<ed>`-style engineering post-mortem).** Honestly document real failures encountered during the project and how AI-assisted development + guardrails caught (or missed) them: (1) race conditions & double-reservation before partial unique index + CAS, (2) `SUBMISSION_UNKNOWN` / `CANCEL_REQUESTED` quarantine traps, (3) predictive cold-start showing *lower* utilization than progressive (`24.68%` vs `63.12%`) because safety clamped bursts, (4) `console.html` shipping 6 silent schema-mismatch bugs (`ENGAGED`, `p95_latency_ms`, `+-38.44%`), (5) `overdial_multiplier` silently ignored & `OutboxDispatcherService` never wired into `app.py`, (6) Python 3.13/packaging/Redis/ML/LLM edge cases hit on Days 1–6. End with **"How I make AI catch its own mistakes"** (automated evals, AST zero-bypass tests, adversarial reviews, CI). | 1.25h | 7.5 |
| 7.7 | **Polish `README.md`, Architecture Docs & Screenshots.** Capture 4–6 clean screenshots into `docs/screenshots/` (System Overview, ML Calibration/Drift, AI Investigation + LangFuse Trace, Human Approval Queue, Live Call Activity, Benchmarks). Rewrite `README.md` with: live demo URL + read-only reviewer credentials (safe viewer account!), CI badge, 3-paradigm Mermaid diagram, honest test/eval/benchmark summary (explicitly labeling synthetic ML & mock carriers), 1-command `docker compose up` quickstart, and link to `WHAT_BROKE.md`. Update `docs/ARCHITECTURE.md`, `docs/ADR.md` (ADR-013 ML, ADR-014 LangGraph+HITL, ADR-015 Railway). | 1.75h | 7.5, 7.6 |
| 7.8 | **Final fresh-clone reproducibility check & `v1.0.0` release.** Verify `git status` clean, zero secrets committed (`git log -p` quick check), test cloning the repo into a fresh temp folder and booting via `docker compose up --build` (or validating CI green on `main`). Create GitHub Release **`v1.0.0`** with concise summary & live demo link. Complete `FINAL_ACCEPTANCE_CHECKLIST.md`. | 1.0h | 7.7 |

---

## 4. Files and Directories

**Created:**
- `.github/workflows/ci.yml`
- `docker-compose.prod.yml`
- `docs/DEPLOYMENT.md`
- `WHAT_BROKE.md`
- `docs/screenshots/*.png`

**Modified:**
- `README.md`
- `docs/ARCHITECTURE.md`, `docs/ADR.md`
- `docs/roadmap/FINAL_ACCEPTANCE_CHECKLIST.md`

---

## 5. Technology & Dependencies

- GitHub Actions (free tier on public repos)
- Railway (PostgreSQL 16, Redis 7, API, Worker, Frontend)
- LangFuse Cloud (Hobby free tier)
- Optional: Slack Incoming Webhook, UptimeRobot free monitor

---

## 6. Dependencies

- Requires Day 6 green (`v0.6.0-verified`).
- Tasks `7.3–7.5` require user-owned Railway & optional LangFuse/LLM/Slack accounts/keys.

---

## 7. Complete Deployment Checklist (Railway)

1. Provision Railway project + **PostgreSQL 16** + **Redis 7**.
2. Set variables (`APP_ENV=production`, `JWT_SECRET`, `ADMIN_USER`/`ADMIN_PASS`, `VIEWER_USER`/`VIEWER_PASS`, `DATABASE_URL` ref, `REDIS_URL` ref, `WEBHOOK_SECRET_MOCK_A`, `WEBHOOK_SECRET_MOCK_B`, `CORS_ORIGINS`, `RUN_WORKERS_IN_API=false`, `ENABLE_CAMPAIGN_SCHEDULER=false` or safe slow interval, optional LLM/LangFuse/Slack keys).
3. Deploy **`api`** service (runs `alembic upgrade head` pre-deploy / start).
4. Deploy **`worker`** service (`python -m smartdialer.worker`).
5. Deploy **`frontend`** service (Nginx SPA pointing to `api` public URL or proxying).
6. Run `seed_demo.py` once (idempotent).
7. Verify `/health`, `/health/ready` (DB+Redis `ok`), `/metrics`.
8. Run authenticated smoke test (viewer `403`, admin dialer cycle, worker outbox drain, ML row, agent investigation, HITL approve).
9. Verify LangFuse trace & optional Slack notification.
10. Verify public HTTPS URL from incognito browser (zero console/CORS errors).
11. Configure uptime monitor on `/health`.
12. Publish GitHub Release `v1.0.0`.

---

## 8. Acceptance Criteria

- [ ] GitHub Actions CI is **green** on `main` (backend unit/ML/evals, live PG+Redis integration, frontend build/test, Docker build).
- [ ] Public HTTPS URL serves the live React/TS dashboard connected to live API + Worker + Postgres 16 + Redis 7.
- [ ] Demo `viewer` login works safely (read-only; cannot mutate campaigns or execute cycles).
- [ ] `README.md` includes live URL, quickstart, architecture diagram, honest disclosures, and screenshots.
- [ ] `WHAT_BROKE.md` tells an authentic, technical post-mortem grounded in real bugs from this repo.
- [ ] GitHub Release `v1.0.0` published; zero secrets leaked in repo history.

---

## 9. Expected Deliverables

- Live publicly deployed SmartDialer application + green CI badge.
- Polished GitHub repo (`README.md`, `WHAT_BROKE.md`, `docs/DEPLOYMENT.md`, `docs/screenshots/`).
- Tag & release `v1.0.0`.

---

## 10. Risks & Contingency

- **Risk:** Railway trial credits exhausted or no card available → *Mitigation:* Fall back to **free local `docker compose up` + recorded 2-min demo video linked in README + Fly.io/Render single-service notes**, clearly stating why always-on worker/DB isn't left running free. Never pretend a dead URL is live!
- **Risk:** Nginx private networking DNS difference on Railway → *Mitigation:* Pass `VITE_API_BASE_URL=https://<api>.up.railway.app` at build time and explicitly allow the frontend HTTPS origin in `CORS_ORIGINS`.

---

## 11. Git Checkpoints

1. `ci: add GitHub Actions workflow for backend, PG+Redis integration, frontend, and Docker`
2. `build(deploy): add docker-compose.prod.yml and deployment runbook`
3. `docs: add WHAT_BROKE.md post-mortem, screenshots, and updated README/ADR`
4. `chore(release): finalize acceptance checklist and tag v1.0.0`
