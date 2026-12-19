# Requirements Traceability Matrix — Deriv JDs → SmartDialer

> Maps both Deriv Job Descriptions (*AI Engineer - Early Careers* & *Applied AI Engineer*, Dubai) to exact existing/planned modules, target day, and objective verification method.

---

## 1. Combined JD Alignment Summary

| Dimension | Pre-Upgrade | Post-Day-7 Target |
| :--- | :---: | :---: |
| Deterministic Systems, Safety & Guardrails | Strong (95%) | **100%** |
| Python Backend, PostgreSQL & Transactions | Strong (90%) | **100%** |
| Machine Learning & Predictive Pipelines | Gap (20% — EWMA stats only) | **90%** |
| LLM Agents, LangGraph & Observability (LangFuse) | Gap (10% — rule checkers only) | **90%** |
| Human-in-the-Loop & Autonomous Collaboration | Gap (0%) | **90%** |
| TypeScript & Full-Stack Dashboard | Gap (10% — buggy vanilla JS) | **90%** |
| Redis, Docker, CI/CD & Cloud Deployment | Gap (10% — no Redis/Docker/CI/deploy) | **90%** |
| AI-Native Story, GitHub Repo & "What Broke" | Gap (15% — local folder, no git) | **90%** |
| **Overall Technical Match (excl. years of exp.)** | **~30–35%** | **~85–90%** |

---

## 2. Detailed JD-to-Implementation Matrix

### JD 1 — AI Engineer (Early Careers)

| JD Requirement | Current Evidence | Planned Implementation | Day | Verification Method |
| :--- | :--- | :--- | :-: | :--- |
| Ship production Python (beyond notebooks) | `src/smartdialer/**` (clean layered DDD) | `pyproject.toml`, `worker.py`, structured logging, `/metrics`, auth/RBAC, Docker | 1, 2 | `pip install -e .`, `docker compose up`, CI green |
| Ship production **TypeScript** | None (`console.html` vanilla JS) | `frontend/` React + TypeScript + Vite SPA (10 views) | 5 | `npx tsc --noEmit && npm test && npm run build` |
| Paradigm 1: **Deterministic systems** | FSMs, `SafetyController`, CAS/`SKIP LOCKED`, `idx_calls_active_agent`, outbox | Preserved unchanged; worker wired | 1 | `pytest tests/unit tests/concurrency tests/integration` |
| Paradigm 2: **Predictive models (ML)** | `ewma.py` & `engine.py` (statistical only) | `src/smartdialer/ml/` (`scikit-learn` calibrated classifier, eval metrics, drift gate, EWMA fallback, feedback table) | 3 | `scripts/train_ml_model.py`, `pytest tests/ml/`, `docs/ML_EVALUATION.md` |
| Paradigm 3: **Agentic systems (LLMs)** | Rule-based `ISupervisoryAgent` only | `src/smartdialer/agentic/` (`LangGraph` `StateGraph`, OpenAI/Anthropic + fallback, read-only tools, checkpointer) | 4 | `scripts/run_agent_evals.py`, `pytest tests/evals/` |
| **Guardrails & learning from failure** | Non-bypassable `SafetyController`, quarantine states, adversarial audit reports | Hallucinated call-ID check, PII scrubber, prompt-injection tests, zero-bypass AST tests, prediction→outcome feedback loop, LangFuse feedback scores | 3, 4, 5 | `test_ml_safety_non_bypass.py`, `test_agent_zero_bypass.py`, 18 golden evals |
| **OpenAI / Anthropic APIs** | None | `src/smartdialer/agentic/llm_client.py` (provider-agnostic + deterministic fallback) | 4 | Mocked + live LLM run verified in LangFuse |
| **LangGraph** | None | `src/smartdialer/agentic/graph.py` + `checkpointer.py` | 4 | Graph execution + persistent thread continuity tests |
| **LangFuse** | None | `src/smartdialer/agentic/langfuse_tracer.py` (traces, spans, tokens, latency, feedback) | 4, 5 | Trace ID persisted in `agent_investigations`; screenshot in `docs/screenshots/` |
| **PostgreSQL** | Models + migrations `0001..0004` | Migrations `0005..0006` + live PG 16 in Compose & CI | 2, 3, 4 | All PG integration tests pass in Docker & GitHub Actions |
| **Redis** | Installed lib, zero code | `src/smartdialer/infrastructure/redis/` (heartbeat `ZSET`, rate limiter, cache, fallback) | 2, 6 | `test_redis_integration.py` + `benchmark_redis_vs_db.py` |
| **Docker** | None | Multi-stage `Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml` | 2, 5, 7 | `docker compose up --build` + CI Docker build job |
| **Cloud / AWS deployment** | None | **Railway** (managed PG 16 + Redis 7 + API + Worker + Frontend) — documented AWS upgrade path | 7 | Live HTTPS URL + incognito smoke test + uptime monitor |
| **GitHub repo, live link & "what broke" story** | Not a Git repo | Public `smartdialer-ai`, live URL, `README.md`, `WHAT_BROKE.md` | 1, 7 | Public GitHub link + release `v1.0.0` |

### JD 2 — Applied AI Engineer

| JD Requirement | Current Evidence | Planned Implementation | Day | Verification Method |
| :--- | :--- | :--- | :-: | :--- |
| AI-first spec-to-implementation & automated review | Milestone reports + adversarial audits (archived into `docs/archive/`) | Roadmap specs + CI automated checks + golden evals + `WHAT_BROKE.md` | 1, 4, 7 | Repo history, PRs, CI checks |
| Autonomous AI running continuously & maintaining context | None | Continuous bounded sweep in `worker.py` + persistent LangGraph checkpointing | 4 | `agent_investigations` multi-sweep thread continuity test |
| **Agent-to-human collaboration** (Amy 80/20 + Slack) | None | Risk routing (`LOW` auto-triaged, `MEDIUM+` escalated to `approval_requests` + Slack webhook + Console Approve/Reject) | 4, 5 | `test_approvals_api.py` + live Slack/UI flow |
| **Self-learning feedback loops** | None | ML `actual_answered` backfill + drift monitor + human approval/rejection feedback → LangFuse scores | 3, 5 | `ml_predictions` backfill verified in E2E test; LangFuse feedback call |
| **Full-stack end-to-end ownership** | Backend only (buggy `console.html`) | Python API + Worker + PG + Redis + ML + LangGraph + React/TS SPA + Docker + CI + Railway deploy | 1–7 | Full E2E test + public live demo |
| **Guardrails catching AI mistakes automatically** | `test_safety_non_bypassability.py`, `test_supervisory_non_bypassability.py` | Guardrail node blocking hallucinated IDs/PII + golden evals run on every PR in CI | 4, 7 | CI job `backend-lint-and-unit` fails if any eval regresses |
| **CV artifact: "What broke & what I learned"** | Scattered in milestone MDs | Consolidated, candid **`WHAT_BROKE.md`** (Deriv`<ed>` style) | 7 | Reviewed for real bugs, metrics & technical depth |

---

## 3. Explicitly Non-Claimed / Out-of-Scope Items (Honesty Pledge)

- **2–8 years industry experience & millions of live traders:** Cannot be substituted by a single repo; keep claims honest.
- **Real telecom carrier calls:** MockProviderA/B remain simulated — clearly labeled in README and UI.
- **Synthetic ML data:** Training data is generated deterministically (`is_synthetic: true`) — never presented as real borrower repayment/answer rates.
- **Local benchmarks vs production SLA:** Day 6 Redis/API benchmarks are clearly labeled *local Docker measurements*.
