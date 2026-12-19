# SmartDialer — 7-Day Production & AI Engineering Master Roadmap

> **Status:** PROPOSAL — Awaiting Approval (Zero application code modified, zero packages installed, zero git operations performed)  
> **Audit Date:** 2026-12-19  
> **Workspace:** `d:\Javed\CredResolve`  
> **Target Alignment:** Deriv — *AI Engineer (Early Careers)* & *Applied AI Engineer* (Dubai)  
> **Target Effort:** 7 focused days × 10–12 hrs/day (~75–82 hrs total with AI-assisted development)

---

## Navigation

| Document | Focus |
| :--- | :--- |
| [DAY_1.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_1.md) | Git/GitHub, Repo Hygiene, Packaging, Auth/PII, Outbox Worker, Scheduler & Bug Fixes |
| [DAY_2.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_2.md) | Redis 7 (Hot Availability + Rate Limiting + Cache), Dockerfiles, Docker Compose & Migrations |
| [DAY_3.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_3.md) | Real `scikit-learn` ML Pipeline, Calibration, Drift Detection & EWMA Fallback |
| [DAY_4.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_4.md) | LangGraph Agent Workflow, Provider Abstraction, Checkpointing, LangFuse & Golden Evals |
| [DAY_5.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_5.md) | Human-in-the-Loop Approval Queue, Slack Alerts & React + TypeScript + Vite Dashboard |
| [DAY_6.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_6.md) | Full-Stack Integration, PG/Redis Tests, Concurrency, Chaos, Load Benchmarks & Profiling |
| [DAY_7.md](file:///d:/Javed/CredResolve/docs/roadmap/DAY_7.md) | GitHub Actions CI, Cloud Deployment, Observability, `WHAT_BROKE.md` & Public Launch |
| [REQUIREMENTS_TRACEABILITY.md](file:///d:/Javed/CredResolve/docs/roadmap/REQUIREMENTS_TRACEABILITY.md) | Both Deriv JDs mapped to exact modules, tests, and evidence |
| [RISK_REGISTER.md](file:///d:/Javed/CredResolve/docs/roadmap/RISK_REGISTER.md) | Technical risks, Python 3.13/free-tier blockers, mitigations & contingencies |
| [FINAL_ACCEPTANCE_CHECKLIST.md](file:///d:/Javed/CredResolve/docs/roadmap/FINAL_ACCEPTANCE_CHECKLIST.md) | Binary Day-7 Definition of Done with exact verification commands |

---

## 1. Repository Current-State Audit (Evidence-Based)

### 1.1 Environment Snapshot
| Tool / Runtime | Installed Version | Notes |
| :--- | :--- | :--- |
| Python | `3.13.7` | Watch compatibility with `langgraph`/`langfuse`; pin Docker runtime to `python:3.12-slim` for lowest risk |
| Node / npm | `v22.15.0` / `11.17.0` | Ready for React + TypeScript + Vite |
| Git | `2.47.1.windows.1` | Workspace is **not** a Git repository yet (no `.git/`) |
| Docker | `29.0.1` | CLI installed; Docker Desktop daemon not accessible in sandbox |
| Installed Python libs (key) | `fastapi 0.135.2`, `SQLAlchemy 2.1.9`, `pydantic 2.12.5`, `alembic 1.20.1`, `asyncpg 0.32.0`, `aiosqlite 0.22.1`, `uvicorn 0.42.0`, `httpx 0.28.1`, `redis 7.4.0`, `scikit-learn 1.7.2`, `numpy 2.3.2`, `pandas 2.3.3`, `pytest 9.0.2`, `pytest-asyncio 1.5.0` | **`redis`, `scikit-learn`, `numpy`, `pandas` are installed locally but missing from `requirements.txt`** |
| Missing Python libs | `langgraph`, `langchain-openai`, `langchain-anthropic`, `langfuse`, `openai`, `anthropic`, `joblib` (transitive via sklearn), `structlog` / `prometheus-client` | Need to be added cleanly on Days 1–4 |

### 1.2 Baseline Test Verification
- Executed just now: `python -m pytest tests/unit tests/concurrency tests/api tests/simulation -q --tb=short` → **323 passed, 0 failed** in `137.38s` (52 test files total across repo: 31 unit, 4 concurrency, 6 integration, 8 simulation, 3 api).
- **Not re-run:** `tests/integration/` (6 PostgreSQL 16 test files; 15 tests per docs) because Docker daemon was unreachable in this environment.
- **Database state:** `smartdialer.db` (4,096 bytes) exists at root with **0 tables** (`alembic upgrade head` has not been run on it).

### 1.3 Status Classification: Reuse vs. Fix vs. Build

| Component | Exact Path(s) | Status | Action in 7-Day Plan |
| :--- | :--- | :--- | :--- |
| Domain Models & FSMs | `src/smartdialer/domain/models/*.py`, `domain/enums.py`, `domain/state_machines/*.py`, `domain/services/atomic_claim.py` | **Implemented & Tested** | **PRESERVE.** Add only new tables via migrations `0005+` |
| Alembic Migrations | `alembic/versions/0001..0004_*.py` | **Implemented** | **PRESERVE.** Append `0005_...`, `0006_...`, `0007_...` |
| Allocation & Leases | `src/smartdialer/application/allocation/{allocator,lease,result}.py` | **Implemented & Tested** | **PRESERVE.** Do not rewrite CAS / `SKIP LOCKED` |
| Predictive Pacing (EWMA + Turnover) | `src/smartdialer/application/pacing/{engine,ewma,models}.py` | **Implemented & Tested** | **EXTEND.** Plug in ML `AnswerProbabilityPredictor` with EWMA fallback |
| Safety Controller | `src/smartdialer/application/safety/{controller,rules,models,recovery}.py` | **Implemented & Tested** | **PRESERVE (non-bypassable).** Add negative tests proving ML/LLM cannot bypass |
| Provider Abstraction & Circuit Breaker | `src/smartdialer/infrastructure/providers/{base,registry,mock_provider_a,mock_provider_b}.py`, `infrastructure/recovery/circuit_breaker.py` | **Implemented** | **KEEP** mocks; remove plain `Bearer <secret>` fallback from prod webhook path & load secrets from env |
| Event Ingestion & Recovery | `src/smartdialer/application/events/provider_event_processor.py`, `infrastructure/recovery/recovery_service.py` | **Implemented & Tested** | **PRESERVE.** Wire into dedicated worker process |
| Outbox Dispatcher | `src/smartdialer/infrastructure/workers/outbox_dispatcher.py` | **Partially Wired** | Code exists (509 lines) with `process_batch()`, **but no `start()`/`stop()` daemon loop and never invoked by `app.py`!** Wire into `worker.py` |
| Campaign Scheduler | *(missing)* | **Missing** | Build continuous async scheduler loop in `worker.py` (off by default or controllable via API/flag) |
| Deterministic Supervisory Agents | `src/smartdialer/application/supervision/**`, `src/smartdialer/agentic/__init__.py` | **Implemented (Rules Only)** | **PRESERVE** as deterministic fallback & read-only tools backing the new LangGraph workflow |
| Simulation & Benchmarks | `src/smartdialer/simulation/**`, `simulation/results/*.json` | **Implemented** | **PRESERVE.** Delete 3 scratch scripts (`det_check.py`, `det_trace_check.py`, `tmp_verify_determinism.py`) |
| Operator Console (HTML/JS) | `src/smartdialer/api/templates/console.html`, `api/routers/console.py` | **Implemented with 6 Bugs** | Replace with React + TypeScript + Vite SPA on Day 5 (keep `/api/simulation/benchmarks/*` router, fix bugs on Day 1 or cleanly deprecate `/console`) |
| `overdial_multiplier` API param | `src/smartdialer/api/schemas/dialer.py`, `api/routers/dialer.py` | **Broken / Ignored** | `DialerRunRequest` accepts it, `run_dialer_cycle()` ignores it — wire safely (clamped by SafetyController!) or remove |
| Missing `GET /api/calls` | *(missing)* | **Missing** | Needed for Live Call Activity view in React dashboard |
| Borrower PII masking | `src/smartdialer/api/schemas/borrower.py`, `api/routers/borrowers.py` | **Gap** | Returns raw `name` & `phone_number`; mask by default |
| Auth / RBAC & CORS | `src/smartdialer/api/app.py` | **Gap** | No auth; `allow_origins=["*"]` with `allow_credentials=True` |
| `/health/ready` DB/Redis probe | `src/smartdialer/api/app.py` | **Incomplete** | Does not run `SELECT 1` or Redis `PING` |
| Python packaging | *(missing `pyproject.toml`)* | **Missing** | `import smartdialer` fails outside `pytest` (`pytest.ini` sets `pythonpath = src`). README `uvicorn smartdialer.main:app` fails out of the box |
| Metrics / Observability | `src/smartdialer/metrics/__init__.py` (27 bytes) | **Empty** | Add structured JSON logging, Prometheus `/metrics` & LangFuse tracing |
| Redis | *(not in `src/`)* | **Missing** | Add on Day 2 for hot agent heartbeat sorted set, rate limiting & cache |
| ML Pipeline | *(not in `src/`)* | **Missing** | Build `src/smartdialer/ml/` on Day 3 |
| LangGraph + LangFuse + Evals | *(not in `src/`)* | **Missing** | Build `src/smartdialer/agentic/` workflow + `tests/evals/` on Day 4 |
| HITL Approval Queue + Slack | *(not in `src/`)* | **Missing** | Build on Day 5 |
| React + TypeScript Frontend | *(missing)* | **Missing** | Build `frontend/` on Day 5 |
| Docker, Compose, GitHub Actions | *(missing)* | **Missing** | Build on Days 2 & 7 |
| Repo hygiene & Docs drift | 14 root `MILESTONE_*.md` / report files; stale `README.md` snippets & `333` badge; `OPERATOR_CONSOLE_PLAN.md` contradicts `progressive_vs_predictive.json` (`+16.7%` vs `-38.44%`) | **Drift** | Archive milestone reports into `docs/archive/`, fix doc drift on Days 1 & 7 |

---

## 2. Target Architecture & Non-Negotiable Safety Invariant

```mermaid
flowchart LR
    subgraph Frontend ["React + TypeScript + Vite (frontend/)"]
        UI["Operator & AI Supervision Console\n(Auth Token / Role-Gated)"]
    end

    subgraph Backend ["Python 3.12 / FastAPI + Workers"]
        API["FastAPI API Service\n(Auth, PII Masking, Rate Limit, /metrics)"]
        WORKER["Background Worker Process\n(Outbox Dispatcher, Recovery,\nCampaign Scheduler, Agent Sweep)"]
        ML["ML Predictor (scikit-learn)\nP(answer) + Calibration + Drift Gate\n→ Fallback: EWMA"]
        PACING["PredictivePacingEngine\n(Turnover Formula — Advisory Only)"]
        SAFETY["Deterministic SafetyController\n(NON-BYPASSABLE GATE)"]
        ALLOC["CallAllocator\n(CAS / SKIP LOCKED + Outbox)"]
        GRAPH["LangGraph Agent Workflow\n(OpenAI / Anthropic + Fallback)\nRead-Only Tools + Checkpoint Memory"]
        HITL["Approval Queue & Audit Trail\n(+ Optional Slack Webhook)"]
    end

    subgraph Data ["Data & Observability"]
        PG[("PostgreSQL 16\nPrimary Source of Truth\nidx_calls_active_agent")]
        REDIS[("Redis 7\nHot Agent Heartbeats,\nRate Limit, Cache, Agent State")]
        LF["LangFuse\nTraces, Tokens, Latency,\nFeedback Scores, Evals"]
    end

    UI -->|"Authenticated REST"| API
    API --> PG
    API --> REDIS
    WORKER --> ML
    ML -->|"answer_rate_est (fallback: EWMA)"| PACING
    PACING -->|"PacingProposal (advisory)"| SAFETY
    API -->|"POST /api/dialer/run"| ML
    SAFETY -->|"Authorized quota ONLY"| ALLOC
    ALLOC --> PG
    WORKER -->|"Outbox poll & dispatch"| PG
    WORKER -->|"Read-only telemetry"| GRAPH
    GRAPH -.->|"Traces & tool spans"| LF
    GRAPH -->|"Low-risk: auto-triage\nHigh-risk: escalate"| HITL
    HITL --> PG
    HITL -.->|"Human feedback score"| LF
```

**Core invariant preserved across every layer:**
> **ML predicts → LLM investigates and recommends → Deterministic Safety Controller authorizes → Backend executes.**

Zero ML models, LangGraph nodes, or human approval buttons are granted direct access to `CallAllocator`, `ITelecomProvider`, or unprotected state transitions. Approval of an escalated call records an audit-logged operator decision and (where actionable) triggers only authorized deterministic reconciliation/control services.

---

## 3. Seven-Day Timeline Overview

| Day | Theme | Hours | Primary Deliverable | Key Gate |
| :---: | :--- | :---: | :--- | :--- |
| **[Day 1](file:///d:/Javed/CredResolve/docs/roadmap/DAY_1.md)** | Git, Hygiene, Packaging, Auth/PII, Outbox Worker, Scheduler & Bug Fixes | 11–12h | Clean, reproducible, runnable backend (`api` + `worker`) on GitHub | Existing 323+ tests pass + auth/worker/scheduler tests green |
| **[Day 2](file:///d:/Javed/CredResolve/docs/roadmap/DAY_2.md)** | Redis 7, Multi-Stage Docker, Docker Compose & Live Infra Tests | 10–11h | Full backend stack running via `docker compose up` (Postgres 16 + Redis 7 + API + Worker) | Live PG 16 (all 15 integration tests) + Redis tests green |
| **[Day 3](file:///d:/Javed/CredResolve/docs/roadmap/DAY_3.md)** | Real `scikit-learn` ML Pipeline + Drift Gate + EWMA Fallback | 10–11h | Trained calibrated answer-probability model integrated with `PredictivePacingEngine` | Offline eval (ROC-AUC/Brier/ECE) + drift fallback + safety regression green |
| **[Day 4](file:///d:/Javed/CredResolve/docs/roadmap/DAY_4.md)** | LangGraph Agent + Provider Abstraction + LangFuse + Golden Evals | 11–12h | Real stateful LangGraph investigator with deterministic fallback & LangFuse tracing | 18+ golden scenario evals + zero-bypass AST/runtime tests green |
| **[Day 5](file:///d:/Javed/CredResolve/docs/roadmap/DAY_5.md)** | HITL Approval Queue, Slack Alerts & React + TypeScript + Vite Dashboard | 11–12h | Complete full-stack app with all 10 required dashboard views | `tsc --noEmit && vite build` clean + end-to-end HITL flow working |
| **[Day 6](file:///d:/Javed/CredResolve/docs/roadmap/DAY_6.md)** | Integration, Concurrency, Chaos/Degradation, Load Benchmarks & Profiling | 10–11h | Integrated, chaos-tested, benchmarked system (PG + Redis + ML + Agent + UI) | Full matrix green; before/after Redis pacing benchmark documented |
| **[Day 7](file:///d:/Javed/CredResolve/docs/roadmap/DAY_7.md)** | GitHub Actions CI, Cloud Deployment (Railway), Docs, `WHAT_BROKE.md` & Launch | 10–11h | Public live URL, green CI badge, polished README, screenshots & `WHAT_BROKE.md` | Fresh-clone reproducibility + live smoke tests pass |

**Total Estimated Effort:** **73–80 hours** (tight but achievable in 7 × 10–12h days with AI-assisted coding *if* we ruthlessly enforce MVP boundaries below).

---

## 4. Honesty Check: Minimum Viable 7-Day Scope vs. Deferred Items

Completing *all* 7 days to perfection in 7 calendar days leaves almost zero buffer for external issues (cloud provisioning quirks, Python 3.13 wheel conflicts, LLM API rate limits). **If a day slips >2 hours, cut from the right column — never compromise safety, security, or tests.**

| Core 7-Day MVP (Must Ship) | Deferrable if Time-Boxed (Post-Day-7 Backlog) |
| :--- | :--- |
| Clean GitHub repo + `pyproject.toml` + API/Worker split + Outbox loop | Real telecom carrier integration (Twilio/Plivo/Exotel — keep Mock A/B, disclose clearly) |
| JWT/API-key auth (Admin/Supervisor/Viewer) + PII masking + strict CORS | Full OAuth2/OIDC SSO / enterprise IdP |
| Redis hot agent heartbeat sorted set + rate limiting + `/health/ready` | Multi-region Redis Cluster / Postgres read replicas / campaign sharding |
| `scikit-learn` calibrated `LogisticRegression` / `HistGradientBoosting` + drift gate + EWMA fallback | Online incremental model retraining daemon / hyperparameter sweep UI |
| LangGraph agent (OpenAI/Anthropic + deterministic fallback) + Postgres checkpointing + LangFuse tracing + 18 golden evals | Multi-agent autonomous negotiation / self-modifying prompts |
| Persistent HITL approval queue + Slack webhook + feedback → LangFuse | Full bidirectional Slack interactive Block Kit buttons (use webhook notification + Console approval button for Day 5!) |
| React + TypeScript + Vite dashboard (10 views, clean dark NOC theme) | WebSockets push (5s polling with pause toggle is clean & reliable), Playwright E2E suite (do targeted Vitest + API tests on Day 6) |
| Docker Compose + GitHub Actions CI + **Railway** public deployment + `WHAT_BROKE.md` | AWS ECS/Terraform IaC, Kubernetes Helm charts, full Grafana stack (expose Prometheus `/metrics` endpoint ready for scraping) |

---

## 5. Deployment Platform Recommendation

| Platform | PostgreSQL 16 | Redis 7 | Background Worker | Docker & Vite SPA | Cost Reality | Complexity | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Railway** | Managed one-click | Managed one-click | First-class separate service from same repo | Native Dockerfile builds | ~$5–15/mo (usage-based; trial credits expire) | **Low** | **RECOMMENDED** |
| Render | Free DB **expires in 30 days** & sleeps | Free Redis is ephemeral | Background workers **paid only** ($7+/mo/service) | Native | ~$21+/mo for always-on DB+Redis+Worker+API | Low | Good backup |
| Fly.io | Unmanaged/Supabase or Fly Postgres (ops burden) | Upstash Redis add-on | Separate process group | Native Docker | ~$5–15/mo | Medium | Good if familiar |
| AWS EC2/ECS | RDS ($15+/mo) or self-hosted | ElastiCache ($12+/mo) | ECS Fargate service | ECR + ALB + IAM | ~$35–80+/mo | **High** (1.5–2 days alone) | Defer post-Day-7 |

**Recommended Production-Style Stack:**
- **Railway** hosting: `postgres-16`, `redis-7`, `api` (Dockerfile), `worker` (same Dockerfile, worker CMD), and `frontend` (static Nginx Dockerfile build).
- **LangFuse Cloud (Hobby free tier)** for zero-infra LLM tracing & feedback scoring (zero extra RAM needed on Railway!).
- **Slack Incoming Webhook** (optional free workspace webhook).
- *Zero-budget fallback:* Full local `docker compose up` + Loom/MP4 walkthrough + public GitHub + free Vercel/Netlify frontend preview (clearly labeled as static/mocked unless connected to live backend).

---

## 6. Proposed Final Repository Structure

```text
CredResolve/
├── .github/workflows/ci.yml        # Day 7: lint, pytest (PG+Redis), ML eval, agent eval, TS build
├── .env.example                    # Complete documented env vars (no secrets!)
├── .gitignore
├── Dockerfile                      # Multi-stage Python 3.12 (serves both api & worker)
├── docker-compose.yml              # postgres:16, redis:7, api, worker, frontend
├── docker-compose.prod.yml         # Optional hardened overrides
├── pyproject.toml                  # Clean package metadata (src layout) + tool configs
├── requirements.txt                # Pinned runtime dependencies
├── requirements-dev.txt            # Test/lint/eval dependencies
├── alembic.ini
├── alembic/versions/               # 0001..0004 (existing) + 0005_ml + 0006_hitl_agent + 0007_audit
├── README.md                       # Rewritten: 3-paradigm architecture, live URL, quickstart, badges
├── LICENSE                         # MIT
├── WHAT_BROKE.md                   # Deriv<ed>-style failure & AI-native engineering post-mortem
├── docs/
│   ├── archive/                    # Moved 14 historical MILESTONE_*.md & OPERATOR_CONSOLE_PLAN.md
│   ├── roadmap/                    # This 11-file roadmap suite
│   ├── ARCHITECTURE.md             # Updated HLD/LLD incl. ML + LangGraph + Redis + HITL
│   ├── STATE_MACHINES.md
│   ├── ADR.md                      # Extended with ADR-011..015 (Redis, ML, LangGraph, HITL, Deploy)
│   ├── ML_EVALUATION.md            # Day 3: synthetic dataset disclosure, ROC-AUC/Brier/calibration
│   ├── AGENT_ARCHITECTURE.md       # Day 4: graph topology, tools, guardrails, LangFuse, evals
│   ├── DEPLOYMENT.md               # Day 7: Railway + Docker Compose runbook
│   ├── SIMULATION_AND_BENCHMARKS.md# Updated with Redis vs DB-scan before/after numbers
│   └── screenshots/                # Day 7: real screenshots of live dashboard & LangFuse traces
├── frontend/                       # Day 5: React + TypeScript + Vite SPA
│   ├── Dockerfile                  # Multi-stage node build -> nginx static serve
│   ├── nginx.conf
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
│       ├── api/                    # Typed client + auth interceptor
│       ├── components/             # Layout, badges, charts, modals
│       ├── pages/                  # 10 views (Overview, Campaigns, Calls, Agents, ML, AgentsAI, Approvals, Providers, Safety, Benchmarks)
│       └── types/
├── models/                         # Saved ML artifact + metadata JSON (small, versioned or generated via script)
├── scripts/
│   ├── seed_demo.py                # Idempotent demo campaign/agent/borrower/alert seeding
│   ├── train_ml_model.py           # Day 3: reproducible synthetic dataset + training + eval report
│   └── run_agent_evals.py          # Day 4: golden-scenario CLI runner
├── simulation/results/             # Existing JSON benchmark artifacts (+ Day 6 Redis comparison)
├── src/smartdialer/
│   ├── main.py                     # FastAPI entrypoint
│   ├── worker.py                   # Day 1: standalone background worker entrypoint
│   ├── core/                       # Day 1: pydantic-settings config, structured logging, auth/security
│   ├── metrics/                    # Day 1/6: Prometheus metrics registry & helpers
│   ├── api/                        # Existing routers + auth + /api/calls + /api/ml + /api/agentic + /api/approvals
│   ├── application/                # Preserved allocation, pacing, safety, events, supervision
│   ├── domain/                     # Preserved models/FSMs + new ML & HITL ORM models
│   ├── infrastructure/             # Preserved providers/recovery/outbox + new redis/ & notifications/
│   ├── ml/                         # Day 3: dataset, features, trainer, predictor, drift_monitor
│   ├── agentic/                    # Day 4: LangGraph workflow, llm_client, tools, prompts, state, checkpointer, langfuse_tracer
│   └── simulation/                 # Preserved (3 scratch scripts removed)
└── tests/
    ├── unit/                       # Existing + Day 1/3/4/5 unit tests
    ├── concurrency/                # Existing
    ├── integration/                # Existing 6 PG tests + new Redis + worker E2E tests
    ├── ml/                         # Day 3: ML training, calibration, drift fallback, safety tests
    ├── evals/                      # Day 4: 18+ golden-scenario agent evals + zero-bypass tests
    ├── simulation/                 # Existing
    └── api/                        # Existing + auth/PII/calls/approvals tests
```

---

## 7. Global Engineering Rules Enforced Daily

1. **Preserve working code:** Do not rewrite `CallAllocator`, `SafetyController`, `CallStateMachine`, `AgentStateMachine`, `ProviderEventProcessor`, or the 5 deterministic `ISupervisoryAgent` classes.
2. **Safety is non-bypassable:** Every PR/day must keep `test_safety_non_bypassability.py` and `test_supervisory_non_bypassability.py` passing, plus new tests proving ML & LLM cannot bypass `SafetyController`.
3. **Verify before advancing:** No day ends with failing tests.
4. **Real implementations only:** Real `redis-py`, real `scikit-learn` training/evaluation, real `langgraph` `StateGraph` + checkpointer, real `langfuse` SDK hooks, real React + TypeScript build.
5. **Honest synthetic labeling:** Synthetic ML data, mock telecom providers, and simulated benchmarks must be labeled as such in code, API responses, UI, and docs.
6. **Graceful degradation:** API & dialing core continue safely if OpenAI/Anthropic, LangFuse, Redis, ML artifact, or the agent worker is down.
7. **Reproducibility:** Clean clone + `.env` + `docker compose up` works end-to-end.
8. **Security by default:** No secrets committed, PII masked in responses/logs/LLM prompts, auth required on mutating and admin routes, webhooks verified strictly by HMAC+timestamp in non-dev envs.
9. **No fake completion:** Mark checklist items done only with command output evidence.

---

## 8. Git Strategy & Documentation Standards

- **Repo name:** `smartdialer-ai` (or `smartdialer`) — **Description:** *"Safety-first predictive dialer combining deterministic concurrency/FSM guardrails, calibrated scikit-learn pacing, LangGraph autonomous investigation agents, LangFuse observability, HITL approval workflows, and a React/TypeScript operator console."*
- **Visibility:** **Public** (required so Deriv recruiters & engineers can inspect code, CI, and commits directly).
- **License:** **MIT** (portfolio/showcase standard; verify no proprietary assignment conflict before publishing).
- **Branching:** `main` (always green, protected after CI lands on Day 7) + short-lived feature branches per day (`day/01-foundation`, `day/02-redis-docker`, …, `day/07-deploy-docs`) merged via PR so GitHub shows clean engineering hygiene.
- **Commit conventions:** Conventional Commits (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`, `ci:`).
- **Release tags:** `v0.1.0-foundation` (Day 1), `v0.2.0-infra` (Day 2), `v0.3.0-ml` (Day 3), `v0.4.0-agentic` (Day 4), `v0.5.0-fullstack` (Day 5), `v0.6.0-verified` (Day 6), `v1.0.0` (Day 7 public launch).
