# WHAT_BROKE.md — Engineering Post-Mortem & Lessons Learned

This document records the **real failures, silent bugs, and performance regressions** encountered while building SmartDialer from prototype to production-ready stack — and how deterministic guardrails, adversarial tests, and CI caught them.

---

## 1. Double-Reservation Race Under Concurrent Dialer Cycles
- **What Broke:** Early allocation used a read-then-write check (`SELECT` available agent -> `UPDATE`), allowing two concurrent workers to lease the same `AVAILABLE` agent and dispatch two calls for one human operator.
- **Root Cause:** Non-atomic read/modify/write without row-level Compare-And-Swap (`WHERE status = 'AVAILABLE' AND version = :v`) or a database partial unique index.
- **Fix & Verification:** Added optimistic `version` fencing, conditional atomic `UPDATE ... RETURNING`, and a PostgreSQL partial unique index (`uq_active_call_per_agent` on `calls(agent_id) WHERE status IN (...)`). Verified with 20-task / 20-thread concurrency tests against live PostgreSQL 16 (`tests/integration/test_postgresql_allocation_concurrency.py`).

## 2. `SUBMISSION_UNKNOWN` & `CANCEL_REQUESTED` Quarantine Traps
- **What Broke:** When a provider HTTP call timed out after DB allocation (`SUBMISSION_UNKNOWN`) or a late `ANSWERED` webhook arrived after `CANCEL_REQUESTED`, naive retry logic risked double-dialing the borrower or silently releasing a busy agent.
- **Fix & Verification:** Introduced deterministic recovery fencing (`AGENT_OCCUPANCY_UNKNOWN` quarantine) and transactional outbox leases so crashed or slow workers cannot release agents until reconciliation resolves the provider state (`tests/unit/test_adversarial_milestone_5.py`).

## 3. Predictive Cold-Start Lower Utilization Than Progressive (`24.68%` vs. `63.12%`)
- **What Broke:** In Scenario A (20% answer rate), predictive pacing achieved **lower** agent utilization than progressive pacing (`24.68%` vs. `63.12%`), which looked like a bug at first glance.
- **Root Cause:** Working as designed — cold-start EWMA uncertainty + strict `SafetyController` abandonment bounds (`max_permitted_abandon_rate = 0.03`) clamped predictive bursts until statistical confidence stabilized. At 50%–70% answer rates, predictive pacing outperformed progressive (`+30.89%` connected calls in Scenario B) with `0` safety violations.

## 4. Six Silent Schema-Mismatch Bugs in the Legacy `console.html`
- **What Broke:** During the Day 1 audit, the vanilla JS operator console appeared to load cleanly (`200 OK`) while silently displaying wrong operational telemetry:
  1. Counted `ENGAGED` agents instead of `CONNECTED` / `RESERVED`.
  2. Read `p95_latency_ms` instead of `latency_ms` (displaying `0ms` for providers).
  3. Rendered `+-38.44%` on negative utilization deltas.
  4. Treated any non-zero violation count inconsistently in benchmark tables.
- **Fix & Verification:** Fixed the legacy console on Day 1, then replaced it on Day 5 with a strict **React 18 + TypeScript** dashboard (`frontend/`) backed by compile-time `tsc --noEmit` contracts and Vitest component tests (`frontend/src/__tests__/Dashboard.test.tsx`).

## 5. Silently Ignored `overdial_multiplier` & Unwired `OutboxDispatcherService`
- **What Broke:** The `PredictivePacingEngine` computed an `overdial_multiplier`, and `OutboxDispatcherService` existed as a class, but neither was wired into the runtime dialer/worker loop — meaning dialer cycles could log allocations without background outbox draining.
- **Fix & Verification:** Wired `overdial_multiplier` into `dialer.py`, implemented `start()`/`stop()` async background loops in `OutboxDispatcherService`, and separated `worker.py` (`RUN_WORKERS_IN_API=false`) so API and worker scale independently.

## 6. Days 2–6 Infrastructure, Redis 10k Scaling & Frontend Test Breakages
- **Alembic `version_num` Overflow on PostgreSQL 16:** Revision IDs exceeded `VARCHAR(32)`; widened `alembic_version.version_num` to `VARCHAR(128)` in `alembic/env.py`.
- **SQLAlchemy Async `MissingGreenlet` in HITL Decide:** Accessing lazy attributes on an ORM object after `await session.rollback()` raised `MissingGreenlet`; fixed by building response DTOs from explicit scalar snapshots before session close.
- **Windows Junction Path Rollup Failure:** `D:\Javed\CredResolve` is a junction to `D:\Javed\SmartDialer`, breaking Vite/Rollup symlink resolution until `resolve: { preserveSymlinks: true }` was added to `frontend/vite.config.ts`.
- **Vitest `ResizeObserver` Crash:** Recharts `ResponsiveContainer` crashed under `jsdom` until `globalThis.ResizeObserver` was stubbed in `Dashboard.test.tsx`.
- **10,000-Agent Redis Crossover (`87.024 ms` p95 vs. Postgres `28.085 ms`):** Day 6 benchmarking proved `AgentPresenceStore` (`SMEMBERS` + Python filtering) is `13.08x` faster at 100 agents and `2.84x` faster at 1,000 agents, but degrades to `0.32x` at 10,000 agents due to `O(N)` Python-side set iteration. Documented honestly in `docs/SIMULATION_AND_BENCHMARKS.md` with a pure-`ZSET` `ZCOUNT` remediation path.

---

## How I Make AI Catch Its Own Mistakes

1. **Deterministic Safety Gate (`Zero-Bypass` Invariant):** Neither ML predictions nor LangGraph LLM outputs can dispatch calls or mutate protected states; AST/unit tests (`test_safety_non_bypassability.py`, `test_supervisory_non_bypassability.py`) assert that no agent class exposes `dispatch` or `override_decision`.
2. **Golden-Scenario Agent Evals:** Every prompt/guardrail change runs against 13 adversarial scenarios (`scripts/run_agent_evals.py`), verifying `0.0` hallucinated call IDs, `0.0` PII leaks, and prompt-injection neutralization.
3. **Live Dependency Chaos Drills:** `tests/integration/test_graceful_degradation.py` intentionally breaks Redis, corrupts the ML `.joblib` file, removes LLM API keys, breaks LangFuse/Slack, and simulates worker crash lease recovery.
4. **4-Job CI Gate:** Every push to `main` runs `ruff`, 350 unit/concurrency/ML/eval tests, 20 live PostgreSQL 16 + Redis 7 integration tests, React TypeScript + Vitest + Vite build, and multi-stage Docker builds.
