# SmartDialer

[![SmartDialer CI](https://github.com/Javed1301/SmartDialer/actions/workflows/ci.yml/badge.svg)](https://github.com/Javed1301/SmartDialer/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-blue)
![TypeScript](https://img.shields.io/badge/TypeScript-React%2018-3178C6)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791)
![Redis 7](https://img.shields.io/badge/Redis-7-DC382D)

A **safety-first predictive outbound dialer** combining deterministic concurrency/FSM guardrails, calibrated scikit-learn answer-probability prediction, bounded **LangGraph** operational investigation agents, **LangFuse** tracing, **Human-in-the-Loop (HITL)** risk-based escalation, and a **React + TypeScript** operator dashboard.

> **Core Architectural Invariant:**  
> `ML predicts -> LangGraph investigates & recommends -> Deterministic SafetyController authorizes -> Backend executes`  
> Neither ML models nor LLM agents can ever dispatch calls, override campaign limits, bypass `SafetyController`, or mutate protected call/agent states.

---

## Architecture Overview

```mermaid
flowchart LR
    UI["React 18 + TypeScript Console"] -->|JWT RBAC| API["FastAPI API (api)"]
    API -->|CAS + Outbox| PG["PostgreSQL 16"]
    API -->|Presence / Rate Limit / Cache| RD["Redis 7"]
    WK["Background Worker (worker)"] -->|SKIP LOCKED| PG
    WK -->|Dispatch| PR["Telecom Providers (Mock A/B)"]
    ML["scikit-learn Predictor + DriftMonitor"] -->|EWMA Fallback| API
    LG["LangGraph Investigator (Read-Only Tools)"] -->|MEDIUM/HIGH Risk| HITL["Approval Queue + Slack"]
    LG -->|Traces & Feedback| LF["LangFuse"]
    SC["Deterministic SafetyController"] -->|Non-Bypassable Gate| API
```

### Key Subsystems
- **Deterministic Core & Concurrency:** Optimistic `version` CAS, PostgreSQL partial unique indexes (`uq_active_call_per_agent`), transactional outbox with `SKIP LOCKED`, HMAC-SHA256 webhook verification, and `SUBMISSION_UNKNOWN` recovery fencing.
- **ML Predictive Pacing (`smartdialer.ml`):** Calibrated `LogisticRegression` trained on **explicitly labeled synthetic historical call data** (`is_synthetic_data: true`), closed-loop `ml_predictions` feedback logging, rolling calibration drift detection, and automatic `EWMA_FALLBACK`.
- **Bounded LangGraph Agent (`smartdialer.agentic`):** Read-only telemetry tools, structured outputs, persistent SQLAlchemy checkpointing, PII scrubbing, call-ID hallucination stripping, **Gemini / OpenAI / Anthropic** support with **deterministic fallback**, and **LangFuse** tracing.
- **Human-in-the-Loop (`smartdialer.application.approvals`):** `LOW` risk auto-triages; `MEDIUM`/`HIGH` escalate to `approval_requests` with `viewer` read-only RBAC, `supervisor`/`admin` approval audit trail, and optional Slack alerts.
- **Operator Console (`frontend/`):** 10-view React 18 + TypeScript + Vite + Tailwind + Recharts dashboard covering System Overview, Campaigns, Live Calls, Agent Availability, ML Insights, AI Investigations, Approval Queue, Provider Health, Safety Controller, and Benchmarks.

---

## Quickstart (1-Command Local Stack)

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api python scripts/seed_demo.py
```

- **Operator Console:** `http://localhost:3000`
- **API Docs (Swagger):** `http://localhost:8000/docs`
- **Health & Readiness:** `http://localhost:8000/health` | `http://localhost:8000/health/ready`
- **Default Demo Roles (dev only):** `viewer` / `change-me-viewer` (read-only), `supervisor` / `change-me-supervisor`, `admin` / `change-me-admin`.

For production overrides and **Railway** cloud deployment instructions, see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Verification, Evaluations & Benchmarks

> [!NOTE]
> **Honest Scope Disclosure:** ML training data (`models/answer_prob_v1.joblib`) is **synthetic** (`is_synthetic_data: true`), telecom carriers are simulated (`MockProviderA`/`MockProviderB`), and benchmark timings are **local Docker measurements, not a production SLA**.

| Check | Result | Details |
| :--- | :--- | :--- |
| **Backend Non-Integration Suite** | **350 passed** | Unit, concurrency, API, ML, evals, simulation (`0` failed, `0` skipped) |
| **Live PG 16 + Redis 7 Integration** | **20 passed** | E2E full stack, 6 chaos/degradation drills, `SKIP LOCKED`, partial unique index |
| **LangGraph Golden-Scenario Evals** | **13 / 13 passed** | `0.0` hallucinated call IDs, `0.0` PII leaks, `1.0` guardrail enforcement |
| **Frontend Vitest + TypeScript + Build** | **7 / 7 passed** | `tsc --noEmit`, Vitest component & auth/RBAC tests, Vite build |
| **Static Lint (`ruff`) & Security** | **0 errors** | `ruff check src tests scripts` clean; `0` secrets in repo/bundle; non-root Docker |
| **ML Evaluation (`answer_prob_v1`)** | **ROC-AUC 0.7042** | Synthetic chronological test split: Brier `0.20333`, ECE `0.0169` |
| **Local Docker Redis vs. Postgres** | **13.08x / 2.84x / 0.32x** | Redis p95 faster at 100 (`2.44ms`) & 1k (`10.86ms`); 10k `O(N)` crossover documented |

---

## Engineering Post-Mortem & Documentation

- **[WHAT_BROKE.md](WHAT_BROKE.md)** — Honest post-mortem of real failures encountered (race conditions, quarantine traps, silent UI schema mismatches, `O(N)` Redis 10k crossover) and how guardrails/evals catch them.
- **[docs/VERIFICATION_REPORT.md](docs/VERIFICATION_REPORT.md)** — Exact Day 6 test counts, security scans, and benchmark results.
- **[docs/SIMULATION_AND_BENCHMARKS.md](docs/SIMULATION_AND_BENCHMARKS.md)** — Scenarios A–D, mode comparisons, and local Docker load benchmarks.
- **[docs/ML_EVALUATION.md](docs/ML_EVALUATION.md)** — Synthetic dataset generation, calibration metrics, and drift/EWMA fallback.
- **[docs/AGENT_ARCHITECTURE.md](docs/AGENT_ARCHITECTURE.md)** — LangGraph topology, guardrails, LangFuse tracing, and golden-scenario evals.
- **[docs/ADR.md](docs/ADR.md)** & **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** — Architecture decision records (ADR-001 to ADR-015) and Railway/Docker deployment runbook.
