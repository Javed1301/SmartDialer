# SmartDialer — Day 6 Verification Report

**Date:** 2026-12-20  
**Scope:** End-to-end verification across backend unit/concurrency/API/ML/evals/simulation tests, live Docker PostgreSQL 16 + Redis 7 integration & graceful degradation tests, LangGraph golden-scenario evaluations, React + TypeScript Vitest component tests & production build, `ruff` static hygiene, bundle/repo secret scans, E2E log PII audit, and local Docker benchmarks.

> [!NOTE]
> All counts and metrics below are **exact observed outputs** from commands executed after the final Day 6 edits. Benchmark timings are **local Docker measurements, not a production SLA**.

---

## 1. Test Suite Summary

| Verification Tier | Command | Result | Scope & Notes |
| :--- | :--- | :--- | :--- |
| **Backend Non-Integration Suite** (`unit`, `concurrency`, `api`, `ml`, `evals`, `simulation`) | `python -m pytest tests/unit tests/concurrency tests/api tests/ml tests/evals tests/simulation -q --tb=short` | **350 passed** (0 failed, 0 skipped, 118.99s) | Covers domain state machine, `SafetyController` invariants & non-bypassability, allocator leases, ML pipeline & drift/EWMA fallback, LangGraph deterministic fallback & guardrails, HITL approval API, and simulation scenarios. |
| **Live Infrastructure Integration Suite** (`integration`) | `python -m pytest tests/integration -q --log-cli-level=INFO --tb=short` | **20 passed** (0 failed, 0 skipped, 24.12s) | Runs against live Docker **PostgreSQL 16** (`smartdialer_test`) and **Redis 7** (DB 15), including `test_e2e_full_stack.py` (campaign -> Redis heartbeat -> ML pacing -> outbox -> webhook -> LangGraph -> `viewer` `403` -> `supervisor` `200`) and `test_graceful_degradation.py` (all 6 chaos scenarios). |
| **Total Pytest Suite** | Combined (`350 + 20`) | **370 passed** (0 failed, 0 skipped) | — |
| **LangGraph Golden-Scenario Evals** | `python scripts\run_agent_evals.py` | **13 / 13 passed** | `hallucinated_call_id_rate: 0.0`, `pii_leak_rate: 0.0`, `guardrail_enforcement_rate: 1.0`, `escalation_accuracy: 1.0`. |
| **Frontend TypeScript, Vitest & Build** | `npx tsc --noEmit`, `npx vitest run`, `npm run build` | **7 / 7 passed** (`150ms`), `tsc` & `vite build` exit `0` | `Dashboard.test.tsx` verifies `AgentsPage`, `ProvidersPage`, `MLInsightsPage`, `ApprovalQueuePage` (`viewer` hides buttons + `supervisor` Approve mutation), `BenchmarksPage`, and HTTP `401` session clearing in `api/client.ts`. |

---

## 2. Static Hygiene, Security & PII Audit

1. **Ruff Linter:** `python -m ruff check src tests scripts` -> **All checks passed!** (`0` errors).
2. **Tracked Repo Secret Scan:** `git grep -n -E "(AIza[0-9A-Za-z_-]{20}|sk-[0-9A-Za-z]{20}|ghp_[0-9A-Za-z]{20}|xoxb-[0-9A-Za-z-]{20})" -- ":!*.lock" ":!.env"` -> **0 matches** (exit `1`).
3. **Vite Production Bundle Secret Scan:** `Select-String` across `frontend/dist/assets/*.js` for backend secret/API-key patterns (`AIza...`, `sk-...`, `ghp_...`, `xoxb-...`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) -> **0 matches**.
4. **E2E Log PII Check:** Live `--log-cli-level=INFO` output during `test_e2e_full_stack.py` and `test_graceful_degradation.py` logged **zero borrower phone numbers, names, or secrets**.
5. **Non-Root Container User:** `Dockerfile` runs as `USER appuser` (`UID 10001`, `GID 10001`).

---

## 3. Local Docker Benchmark Highlights

Measured via `scripts/benchmark_redis_vs_db.py` (`simulation/results/day6_benchmarks.json`) against Docker Compose (`postgres:16-alpine`, `redis:7-alpine`, `credresolve-api`):

- **Agent Presence Lookup (PostgreSQL `COUNT(*)` vs. Redis `AgentPresenceStore`):**
  - **100 agents:** Redis p95 `2.439 ms` vs PostgreSQL p95 `31.899 ms` (**13.08x faster**).
  - **1,000 agents:** Redis p95 `10.859 ms` vs PostgreSQL p95 `30.828 ms` (**2.84x faster**).
  - **10,000 agents:** Redis p95 `87.024 ms` vs PostgreSQL p95 `28.085 ms` (**0.32x** — documented $O(N)$ `SMEMBERS` + Python filtering bottleneck; planned remediation is pure-`ZSET` `ZCOUNT`).
- **ML Inference:**
  - Single prediction: `7.192 ms` mean, `9.951 ms` p95, `10.980 ms` p99 (100 samples).
  - Batch (100 calls/batch): `756.978 ms` mean, `987.205 ms` p95 (30 batches).
- **LangGraph Deterministic Report:** `0.0055 ms` mean, `0.007 ms` p95 (50 samples).
- **Authenticated Concurrent API Load (`http://127.0.0.1:8000`):**
  - `GET /health` (`10 / 25 / 50` concurrent): `724.37 / 438.54 / 417.14 RPS`, `0` errors.
  - `GET /api/dialer/status` (`10 / 25 / 50` concurrent): `121.54 / 131.50 / 170.00 RPS`, `0` errors.
  - `POST /api/dialer/run` (`15` concurrent, `30` requests): `113.67 RPS`, `30/30` `200 OK`, `0` errors.
