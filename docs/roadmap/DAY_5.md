# DAY 5 — Human-in-the-Loop Workflow & React + TypeScript Frontend

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 11.5 hours  
> **Git Tag Target:** `v0.5.0-fullstack`

---

## 1. Objective

Complete the **Human-in-the-Loop (Amy-style 80/20 autonomous + human escalation)** workflow (persistent approval queue, risk-based escalation, decision audit trail, optional Slack webhook notifications, and human feedback pushed straight into LangFuse) and replace the vanilla JS `console.html` with a crisp, typed, production-style **React + TypeScript + Vite** Operator & AI Supervision Dashboard covering all **10 required sections**.

---

## 2. Starting State

- Day 4 completed (`v0.4.0-agentic`): `agent_investigations` & `approval_requests` tables already migrated in `0006`, LangGraph agent creating `PENDING` escalations, LangFuse tracer exposing `record_feedback()`.
- `Node v22.15.0` & `npm 11.17.0` available locally.
- Existing REST APIs ready: `/health`, `/health/ready`, `/metrics`, `/api/auth/token`, `/api/campaigns`, `/api/agents`, `/api/calls`, `/api/dialer/*`, `/api/supervision/*`, `/api/simulation/benchmarks/*`, `/api/ml/*`, `/api/agentic/*`.

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 5.1 | **HITL Approval Queue service & Slack notifier.** Create `src/smartdialer/infrastructure/notifications/slack.py` (optional Incoming Webhook sender using `httpx`, strict timeout `5s`, retries off, PII-free formatted blocks, graceful no-op when `SLACK_WEBHOOK_URL` unset). Create `src/smartdialer/application/approvals/service.py`: lists/filters `approval_requests`, handles `approve()` / `reject()` with **RBAC (`supervisor`/`admin`)**, atomic status CAS (`WHERE status='PENDING'` so two operators can't double-decide!), immutable decision audit log (`decided_by`, `decision_note`, `decided_at`), **fires LangFuse `record_feedback(trace_id, 1.0 or 0.0, note)`**, and — only for explicitly allowlisted safe actions (e.g., `ACKNOWLEDGE_ALERT`, `PAUSE_CAMPAIGN_PROPOSAL` calling authorized `Campaign` service) — executes **through deterministic services, NEVER bypassing `SafetyController`!** Wire Slack call into Day 4's `escalate_hitl_node` (non-blocking). | 2.0h | Day 4 |
| 5.2 | **Approvals API router (`src/smartdialer/api/routers/approvals.py`).** Endpoints (authenticated): `GET /api/approvals` (status/risk/campaign filters, pagination), `GET /api/approvals/{approval_id}` (joined with linked `agent_investigations` summary), `POST /api/approvals/{approval_id}/approve` (`supervisor`/`admin`), `POST /api/approvals/{approval_id}/reject` (`supervisor`/`admin`), `GET /api/approvals/stats` (autonomous auto-triaged vs escalated ratio — surfaces the 80/20 metric!). Add unit/API tests in `tests/api/test_approvals_api.py` (incl. `409 Conflict` double-decision race, `403` viewer rejection, no direct SafetyController bypass). | 1.25h | 5.1 |
| 5.3 | **Scaffold `frontend/` (React 18/19 + TypeScript + Vite + Tailwind CSS + Recharts + Lucide icons).** Configure strict TypeScript (`strict: true`), path aliases, Vite dev proxy to `http://localhost:8000`, env var `VITE_API_BASE_URL`. Create typed API client (`frontend/src/api/client.ts`) handling JWT bearer token storage, `401` redirect to login screen, error normalization, and all response TypeScript interfaces (`frontend/src/types/api.ts`) matching the **actual** Pydantic schemas (zero schema mismatch bugs like the old `console.html`!). | 1.5h | 5.2 |
| 5.4 | **Auth shell, Layout & shared UI components.** Build clean dark NOC-grade shell: Sign-In screen (demo role credentials note clearly shown only when dev mode), persistent left sidebar / top status bar (live API/PG/Redis/Worker indicator, role badge, auto-refresh 5s toggle, Sign Out, quick links to `/docs` & `/metrics`). Shared components: `StatusBadge`, `MetricCard`, `DataTable`, `ErrorBanner`, `ConfirmModal`, `SyntheticDataBanner` (explicit badge on ML & simulation pages!). | 1.5h | 5.3 |
| 5.5 | **Implement Dashboard Views 1–5 (Core Operations):**<br>1. **System Overview:** KPI tiles (API, Postgres, Redis, Recovery, Outbox Worker, Active Calls, Reconciliation Queue, Quarantined Agents) + Autonomous vs Escalated summary.<br>2. **Campaign Management:** List/create campaigns, Pause/Resume, dialing mode, target abandon rate, 2-step confirmed single dialer cycle execution with optional `overdial_multiplier`, authoritative `DialerRunResponse` readout.<br>3. **Live Call Activity:** Paginated table from `GET /api/calls` with status/campaign filter, call lifecycle badge, masked borrower, attempt count, failure reason.<br>4. **Agent Availability:** Correct `AgentStatus` breakdown (`AVAILABLE`, `RESERVED`, `DIALING`, `BRIDGING`, `CONNECTED`, `WRAP_UP`, `PAUSED`, `OFFLINE`, `AGENT_OCCUPANCY_UNKNOWN`), heartbeat freshness indicator, Redis presence hint.<br>5. **Provider Health:** `mock_a` / `mock_b` cards showing `latency_ms` (fixed!), error rate, circuit breaker state (`CLOSED`/`HALF_OPEN`/`OPEN`), consecutive failures, timeout count. | 2.25h | 5.4 |
| 5.6 | **Implement Dashboard Views 6–10 (AI, Safety & Benchmarks):**<br>6. **Safety Controller Status:** Non-bypassable invariant status from `/api/supervision/safety-audit`, 5 deterministic supervisory agent cards, active anomaly alerts, reconciliation worklist (`call_status` fixed!).<br>7. **ML Insights:** Explicit *SYNTHETIC DATA* badge, loaded model version, active source (`ML` vs `EWMA_FALLBACK` + reason), Recharts **calibration reliability curve**, LogisticRegression vs HistGradientBoosting comparison (`ROC-AUC`, `Brier`, `ECE`, Precision/Recall), rolling drift PSI chart & recent predictions.<br>8. **AI Agent Investigations:** Trigger bounded investigation button (`supervisor`/`admin`), table of `agent_investigations` (mode `LLM|DETERMINISTIC_FALLBACK`, risk level, disposition, latency, tokens, **LangFuse trace link**), expandable root-cause + evidence + referenced call IDs.<br>9. **Human Approval Queue:** Filter `PENDING`/`APPROVED`/`REJECTED`, card view showing linked AI investigation rationale, risk badge, decision note textarea, Approve / Reject buttons (2-step confirm for `CRITICAL`), updates LangFuse feedback score immediately!<br>10. **Simulation & Benchmark Explorer:** All 6 artifacts (`scenario_a..d`, `progressive_vs_predictive` with **correct signed deltas**, `load_benchmark` Recharts bar chart) with real pass/fail invariant badges (`violations === 0`). | 2.25h | 5.4 |
| 5.7 | **Frontend Dockerfile (`frontend/Dockerfile` + `nginx.conf`) & wire into `docker-compose.yml`.** Multi-stage build (`node:22-alpine` → `nginx:1.27-alpine`, SPA fallback `try_files`, `/api` reverse proxy to `api:8000` so same-origin works cleanly with zero CORS pain!). Build & verify full stack with `docker compose up --build`. | 0.75h | 5.5, 5.6 |

---

## 4. Files and Directories

**Created:**
- `src/smartdialer/infrastructure/notifications/{__init__,slack}.py`
- `src/smartdialer/application/approvals/{__init__,service}.py`
- `src/smartdialer/api/routers/approvals.py`, `src/smartdialer/api/schemas/approvals.py`
- `tests/api/test_approvals_api.py`
- `frontend/` (complete React + TypeScript + Vite app, `Dockerfile`, `nginx.conf`, `src/api/`, `src/types/`, `src/components/`, `src/pages/` for all 10 views)

**Modified:**
- `src/smartdialer/agentic/graph.py` (trigger non-blocking Slack notification in `escalate_hitl_node`)
- `src/smartdialer/api/app.py`, `src/smartdialer/api/dependencies.py`
- `src/smartdialer/core/config.py`, `.env.example`
- `docker-compose.yml` (add `frontend` service on port `3000` / `80`)

---

## 5. Technology & Dependencies

- **Backend:** No new mandatory Python packages (`httpx` already installed for Slack webhook!).
- **Frontend:** `react`, `react-dom`, `react-router-dom`, `typescript`, `vite`, `@vitejs/plugin-react`, `tailwindcss`, `recharts`, `lucide-react`, `vitest`, `@testing-library/react`.

---

## 6. Dependencies

- Requires Day 4 (`approval_requests` table, `agent_investigations`, `langfuse_tracer.record_feedback`).
- Day 6 adds frontend tests & full end-to-end verification across all 10 dashboard pages.

---

## 7. Testing Strategy

- `pytest tests/api/test_approvals_api.py -v` (auth, RBAC, CAS double-decision `409`, Slack mocked success + failure no-op, LangFuse feedback hook mocked).
- `cd frontend && npx tsc --noEmit && npm run build` (must succeed with zero TypeScript errors).
- Live browser check against `docker compose up`: log in as `admin`, verify all 10 views load real data, trigger 1 dialer cycle, see call in Live Call Activity, trigger 1 AI investigation, approve/reject an escalated item in Approval Queue, verify audit trail & LangFuse feedback call.
- Log in as `viewer` → confirm Approve/Reject/Pause/Execute buttons are hidden or return `403`.

---

## 8. Acceptance Criteria

- [ ] Persistent HITL approval queue supports atomic approve/reject, audit trail, RBAC, and LangFuse feedback scoring.
- [ ] Optional Slack webhook sends formatted PII-free escalation notifications and gracefully no-ops when unset.
- [ ] `frontend/` compiles cleanly (`tsc --noEmit && npm run build`) with zero TypeScript errors.
- [ ] All 10 required dashboard views render real backend API data (no hardcoded mock rows).
- [ ] ML & Simulation views clearly display *SYNTHETIC DATA* badges; delta signs and safety invariant badges are mathematically accurate.
- [ ] `docker compose up --build` serves the complete full-stack app (Frontend + API + Worker + PG 16 + Redis 7).

---

## 9. Expected Deliverables

- HITL approval backend + Slack notifier + tests.
- Complete React + TypeScript + Vite SPA in `frontend/` + `frontend/Dockerfile`.
- Full 5-service `docker-compose.yml` running end-to-end.

---

## 10. Risks & Contingency

- **Risk:** 10 React pages take longer than 4.5h if styling gets over-polished → *Mitigation:* Build reusable `DataTable` + `MetricCard` + `StatusBadge` first and keep a crisp, minimal dark Tailwind layout (zero custom animations or bloat).
- **Risk:** TypeScript/Tailwind v4 config quirks with Vite → *Mitigation:* Use standard well-tested Tailwind setup (`tailwindcss` + `@tailwindcss/vite` or v3 PostCSS) and verify `npm run build` within the first 20 min.
- **Contingency:** Keep legacy `/console` untouched until `frontend/` passes all checks, then clearly mark `/console` deprecated (redirect or banner pointing to React UI).

---

## 11. Git Checkpoints

1. `feat(hitl): add approval queue service, Slack notifier, and /api/approvals router`
2. `feat(frontend): scaffold React + TypeScript + Vite app with typed API client and auth shell`
3. `feat(frontend): implement core operations views (Overview, Campaigns, Calls, Agents, Providers)`
4. `feat(frontend): implement AI, Safety, ML, HITL Approvals, and Benchmarks views`
5. `build(docker): add frontend Dockerfile, nginx proxy, and wire docker-compose` → tag **`v0.5.0-fullstack`**
