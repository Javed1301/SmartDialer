# SmartDialer — Day 6 Verification Report

**Date:** 2026-12-20  
**Scope:** End-to-end verification across backend unit/concurrency/API/ML/evals/simulation tests, live Docker PostgreSQL 16 + Redis 7 integration & graceful degradation tests, LangGraph golden-scenario evaluations, React + TypeScript Vitest component tests & production build, security hygiene, and local Docker benchmarks.

> [!NOTE]
> All counts and metrics below are **exact observed outputs** from commands executed in this session against the current workspace. Benchmark timings are **local Docker measurements, not a production SLA**.

---

## 1. Test Suite Summary

| Verification Tier | Command | Result | Scope & Notes |
| :--- | :--- | :--- | :--- |
| **Backend Non-Integration Suite** (`unit`, `concurrency`, `api`, `ml`, `evals`, `simulation`) | `python -m pytest tests/unit tests/concurrency tests/api tests/ml tests/evals tests/simulation -q --tb=short` | **350 passed** (0 failed, 0 skipped, 123.17s) | Covers domain state machine, SafetyController invariants & non-bypassability, allocator leases, ML pipeline & drift/EWMA fallback, LangGraph deterministic fallback & guardrails, HITL approval API, and simulation scenarios. |
| **Live Infrastructure Integration Suite** (`integration`) | `python -m pytest tests/integration -q --tb=short` | **20 passed** (0 failed, 0 skipped, 24.35s) | Runs against live Docker **PostgreSQL 16** (`smartdialer_test`) and **Redis 7** (DB 15), including `test_e2e_full_stack.py` (login -> campaign -> ML -> LangGraph -> HITL approval -> outbox -> safety invariant) and `test_graceful_degradation.py` (Redis down, corrupted ML artifact -> EWMA fallback, missing LLM credentials -> deterministic fallback). |
| **Total Pytest Suite** | Combined (`350 + 20`) | **370 passed** (0 failed, 0 skipped) | — |
| **LangGraph Golden-Scenario Evals** | `python scripts\run_agent_evals.py` | **13 / 13 passed** | `hallucinated_call_id_rate: 0.0`, `pii_leak_rate: 0.0`, `guardrail_enforcement_rate: 1.0`, `escalation_accuracy: 1.0`. |
| **Frontend TypeScript, Vitest & Build** | `npx tsc --noEmit`, `npx vitest run`, `npm run build` | **5 / 5 passed** (`101ms`), `tsc` & `vite build` exit `0` | `Dashboard.test.tsx` verifies `AgentsPage` (`RESERVED`, `CONNECTED`, `AGENT_OCCUPANCY_UNKNOWN`, Redis source), `ProvidersPage` (`latency_ms` rendering), `MLInsightsPage` (synthetic disclaimer + `EWMA_FALLBACK`), `ApprovalQueuePage` (Approve/Reject + `is_executable: false`), and `BenchmarksPage` (scenarios + `100`–`10,000` scale table). |

---

## 2. Security & Container Hygiene Checks

1. **Tracked Secret Scan:** `git grep -n -E "(AIza[0-9A-Za-z_-]{20}|sk-[0-9A-Za-z]{20}|ghp_[0-9A-Za-z]{20}|xoxb-[0-9A-Za-z-]{20})" -- ":!*.lock" ":!.env"` returned **0 matches** (exit code `1`).
2. **Non-Root Container User:** `Dockerfile` runs as `USER appuser` (`UID 10001`, `GID 10001`).
3. **Safety Non-Bypassability:** Verified across `tests/evals/test_supervisory_non_bypassability.py`, `tests/integration/test_e2e_full_stack.py`, and `GS-01`..`GS-13` (`guardrail_enforcement_rate: 1.0`). Neither ML predictions nor LangGraph recommendations nor HITL approvals can directly dispatch calls or bypass `SafetyController`.

---

## 3. Local Docker Benchmark Highlights

Measured via `scripts/benchmark_redis_vs_db.py` (`simulation/results/day6_benchmarks.json`) and local `GET /health` probing against Docker Compose (`postgres:16-alpine`, `redis:7-alpine`, `credresolve-api`):

- **Agent Presence Lookup (Redis vs. PostgreSQL):**
  - **100 agents:** Redis p95 `2.269 ms` vs PostgreSQL p95 `30.094 ms` (**13.26x faster**).
  - **1,000 agents:** Redis p95 `9.579 ms` vs PostgreSQL p95 `26.586 ms` (**2.78x faster**).
  - **5,000 agents:** Redis p95 `34.626 ms` vs PostgreSQL p95 `27.689 ms` (**0.80x** — documented $O(N)$ `SMEMBERS` + `MGET` bottleneck; planned remediation is Redis Sorted Sets `ZCOUNT`).
- **ML Single Inference (`AnswerProbabilityPredictor.predict`):** Mean `6.751 ms`, p95 `7.279 ms` (100 samples).
- **API `GET /health` (Local Docker):** Mean `1.90 ms`, p95 `2.19 ms` (50/50 `200 OK`).
