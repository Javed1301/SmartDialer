# DAY 6 — Integration, Failure Injection, Testing & Performance Engineering

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 10.5 hours  
> **Git Tag Target:** `v0.6.0-verified`

---

## 1. Objective

Validate the **entire integrated stack** (React UI + FastAPI + Worker + PostgreSQL 16 + Redis 7 + ML + LangGraph + LangFuse + HITL) under real concurrency, fault injection, graceful-degradation drills, frontend component tests, and **honest before/after performance benchmarks** (comparing $O(N)$ DB agent heartbeat scan vs Redis `ZSET` presence lookup), documenting every real measurement and bottleneck without fluff.

---

## 2. Starting State

- Day 5 completed (`v0.5.0-fullstack`): all 5 Docker Compose services running end-to-end.
- Core suites exist for unit, concurrency, PG integration, Redis integration, ML, agent evals, and approvals.

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 6.1 | **Full end-to-end backend integration test (`tests/integration/test_e2e_full_stack.py`).** Against live PostgreSQL 16 + Redis 7: seed campaign/agents/borrowers → authenticate → send agent heartbeats (check Redis `ZSET`) → execute dialer cycle (check ML prediction row logged) → run `OutboxDispatcherService.process_batch()` → deliver HMAC-signed `RINGING`/`ANSWERED`/`COMPLETED` webhooks → verify `ml_predictions.actual_answered` backfilled → trigger `SUBMISSION_UNKNOWN` fault → run LangGraph investigation → verify `approval_requests` row created → approve as `supervisor` → verify `403` for `viewer` → verify zero orphan calls & zero double-reservations! | 2.0h | Day 5 |
| 6.2 | **Graceful degradation & chaos drill suite (`tests/integration/test_graceful_degradation.py`).** Systematically break **each** optional dependency while verifying safe dialing continues and `SafetyController` never weakens:<br>1. Redis stopped/unreachable → API `DEGRADED`, Postgres fallback succeeds.<br>2. ML artifact missing/corrupt → `EWMA_FALLBACK`, pacing stays safe.<br>3. LLM API key invalid / HTTP 500 / timeout → `DETERMINISTIC_FALLBACK` investigation succeeds.<br>4. LangFuse unreachable → zero exceptions leaked.<br>5. Slack webhook 500 / timeout → approval row still persisted.<br>6. Worker crash mid-outbox-dispatch → lease expires, second worker reclaims & fences stale worker. | 1.75h | 6.1 |
| 6.3 | **Concurrency & safety regression audit.** Re-run full unit + concurrency + simulation + live PostgreSQL 16 + ML + evals suites with strict warning/error checks. Fix any flaky timing tests or race conditions discovered (especially `worker.py` concurrent shutdown and `approval_requests` concurrent decide race under Postgres). | 1.5h | 6.1, 6.2 |
| 6.4 | **Frontend automated tests (`frontend/src/__tests__/`).** Add Vitest + React Testing Library tests covering: API auth/401 handling, `AgentAvailability` rendering `RESERVED`/`CONNECTED`/`AGENT_OCCUPANCY_UNKNOWN` properly, `ProviderHealth` displaying `latency_ms`, `Benchmarks` rendering signed negative deltas accurately (`-38.44%`, NOT `+-38.44%`) and non-zero violation as FAIL, `MLInsights` showing *SYNTHETIC DATA* & `EWMA_FALLBACK` badge, `ApprovalQueue` role-gating & approve/reject mutation. Run `npx tsc --noEmit && npm test && npm run build`. | 1.5h | Day 5 |
| 6.5 | **Performance & benchmark suite (`scripts/benchmark_redis_vs_db.py` + load test).** Measure **real local numbers** (explicitly labeled *local Docker benchmark, not production SLA!*):<br>1. **Agent availability lookup latency (100, 1,000, 10,000 agents):** PostgreSQL `COUNT(*)` scan vs Redis `ZCOUNT` — mean, p95, p99.<br>2. **API throughput test** (`httpx`/async load or `locust` smoke test): `/health`, `/api/dialer/status`, `/api/dialer/run` with 10/25/50 concurrent clients — RPS, p50/p95/p99, error rate, rate-limiter `429` behavior.<br>3. **ML inference latency:** single & batch scoring p50/p95/p99.<br>4. **LangGraph deterministic vs LLM latency:** node-by-node timing breakdown.<br>Save raw JSON to `simulation/results/day6_benchmarks.json` & append honest results + bottleneck analysis to `docs/SIMULATION_AND_BENCHMARKS.md`. | 2.0h | 6.1 |
| 6.6 | **Security & static hygiene audit.** Run `ruff check src tests scripts`, scan codebase for accidental secrets/hardcoded tokens (`git grep`), verify zero PII in logs during E2E test run, check Docker container runs as non-root user, verify `frontend` production bundle contains zero backend secrets. | 1.0h | 6.3, 6.4 |
| 6.7 | **Capture Day 6 Verification Report (`docs/VERIFICATION_REPORT.md`).** Record exact test counts by tier (Unit, Concurrency, PG Integration, Redis Integration, E2E, Degradation, ML, Agent Evals, Simulation, Frontend), exact benchmark tables, and any known remaining caveats to disclose honestly in `README.md`. | 0.75h | 6.5, 6.6 |

---

## 4. Files and Directories

**Created:**
- `tests/integration/test_e2e_full_stack.py`
- `tests/integration/test_graceful_degradation.py`
- `frontend/src/__tests__/{App,Benchmarks,ApprovalQueue,MLInsights}.test.tsx`
- `scripts/benchmark_redis_vs_db.py`
- `simulation/results/day6_benchmarks.json`
- `docs/VERIFICATION_REPORT.md`

**Modified:**
- `docs/SIMULATION_AND_BENCHMARKS.md` (append real Redis vs DB & API load numbers — clearly labeled local)
- Any targeted bug fixes uncovered by E2E / chaos / concurrency tests (minimal, surgical diffs only!)

---

## 5. Technology & Dependencies

- `ruff` (linting)
- `vitest`, `@testing-library/react`, `@testing-library/jest-dom`, `jsdom` (frontend devDeps)
- `httpx` (already installed) or `locust` (optional) for async load script

---

## 6. Dependencies

- Requires Day 5 full-stack Compose stack running with Docker Desktop.
- Day 7 publishes verified numbers, badges, and screenshots produced today.

---

## 7. Testing Strategy

- Full backend command: `pytest tests/unit tests/concurrency tests/api tests/ml tests/evals tests/simulation tests/integration -v` (with live PG 16 + Redis 7 running).
- Full frontend command: `cd frontend && npx tsc --noEmit && npm test -- --run && npm run build`.
- `ruff check src tests scripts`.
- Zero failed tests, zero unexplained skips.

---

## 8. Acceptance Criteria

- [ ] End-to-end full-stack test passes against live PostgreSQL 16 + Redis 7.
- [ ] All 6 graceful-degradation/chaos scenarios pass without compromising `SafetyController`.
- [ ] Frontend Vitest suite + TypeScript check + production build all pass.
- [ ] Real Redis vs PostgreSQL benchmark (100/1k/10k) and API load numbers recorded honestly.
- [ ] Security/PII/non-root Docker/secret scan passes with zero critical issues.
- [ ] `docs/VERIFICATION_REPORT.md` matches actual test output 1:1.

---

## 9. Expected Deliverables

- Passing E2E + chaos + concurrency + ML + eval + frontend test suites.
- `simulation/results/day6_benchmarks.json` & updated `docs/SIMULATION_AND_BENCHMARKS.md`.
- `docs/VERIFICATION_REPORT.md`.

---

## 10. Risks & Contingency

- **Risk:** Full suite + 10k benchmark takes long to run on laptop → *Mitigation:* Mark slow tests with `@pytest.mark.slow` (run separately in nightly/full check, fast suite in PR CI!).
- **Risk:** Real bugs found during chaos drills eat into time → *Mitigation:* Budget 1.5h buffer in Task 6.3; defer cosmetic UI polish to Day 7 if needed, **never** defer fixing a real race or safety defect!

---

## 11. Git Checkpoints

1. `test(e2e): add full-stack integration and 6-scenario graceful degradation tests`
2. `test(frontend): add Vitest component tests for critical dashboard views`
3. `perf: add Redis vs Postgres benchmark and API load test script`
4. `docs: add Day 6 verification report and updated benchmark results` → tag **`v0.6.0-verified`**
