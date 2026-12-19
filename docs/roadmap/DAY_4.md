# DAY 4 — LangGraph Autonomous Agent, LangFuse Observability & Golden Evals

> **Parent Plan:** [MASTER_ROADMAP.md](file:///d:/Javed/CredResolve/docs/roadmap/MASTER_ROADMAP.md)  
> **Estimated Time:** 11.5 hours  
> **Git Tag Target:** `v0.4.0-agentic`

---

## 1. Objective

Implement **Paradigm #3 (Agentic Systems / LLMs)** cleanly on top of SmartDialer's existing deterministic supervision layer: a real stateful **LangGraph** investigation workflow supporting **OpenAI & Anthropic** (with automatic deterministic fallback when keys are absent/failing), strictly **read-only** operational tools, **persistent context/checkpointing** in PostgreSQL, **LangFuse** tracing & feedback hooks, Pydantic structured outputs, and an **automated 18-scenario golden evaluation suite** proving accuracy, grounding (zero hallucinated call IDs), PII safety, and **zero dispatch authority**.

**Safety invariant:** The 5 existing deterministic `ISupervisoryAgent` classes remain untouched inside `src/smartdialer/application/supervision/`. LangGraph calls them (via read-only tools) and synthesizes investigations — it **never** receives `CallAllocator`, `ITelecomProvider`, `SafetyController` mutation access, or writable call/agent sessions.

---

## 2. Starting State

- Day 3 completed (`v0.3.0-ml`): PostgreSQL 16 + Redis 7 + Docker Compose running, ML predictor + `/api/ml/drift` working.
- `src/smartdialer/agentic/__init__.py` currently just re-exports the 5 deterministic rule-based `ISupervisoryAgent` classes.
- `langgraph`, `langchain-openai`, `langchain-anthropic`, `langfuse`, `openai`, `anthropic` are **not yet installed**.
- API keys (`OPENAI_API_KEY` or `ANTHROPIC_API_KEY`, `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`) may or may not be available in the user's environment — **the entire workflow and CI must function cleanly in deterministic fallback mode without keys!**

---

## 3. Detailed Implementation Tasks

| # | Task | Est. | Depends On |
| :-: | :--- | :-: | :-: |
| 4.1 | **Install & lock agentic dependencies inside Docker (`python:3.12`) + local venv.** Add `langgraph`, `langgraph-checkpoint-postgres` (or custom lightweight Postgres/SQLite table checkpointer if wheel conflict occurs — keep it real!), `langchain-core`, `langchain-openai`, `langchain-anthropic`, `langfuse`. Verify clean imports & no `pydantic`/`httpx` conflicts with `fastapi 0.135.2` / `pydantic 2.12.5`! | 1.0h | Day 3 |
| 4.2 | **Database migration `0006_add_agent_and_hitl_tables.py`.** Add ORM models in `src/smartdialer/domain/models/agentic.py`: `agent_investigations` (`investigation_id`, `thread_id`, `campaign_id`, `trigger_type`, `mode` `LLM|DETERMINISTIC_FALLBACK`, `model_name`, `langfuse_trace_id`, `risk_level` `LOW|MEDIUM|HIGH|CRITICAL`, `disposition` `AUTO_TRIAGED|ESCALATED_HITL`, `summary`, `root_cause`, `recommended_action`, `referenced_call_ids_json`, `confidence`, `structured_report_json`, `latency_ms`, `token_usage_json`, `created_at`) and `agent_checkpoints` (or use `langgraph-checkpoint-postgres` tables if installed cleanly). Also include `approval_requests` table here so Day 5 doesn't need another migration! (`approval_id`, `investigation_id`, `campaign_id`, `call_id`, `risk_level`, `action_type`, `proposed_payload_json`, `rationale`, `status` `PENDING|APPROVED|REJECTED|EXPIRED`, `decided_by`, `decision_note`, `decided_at`, `feedback_score`, `created_at`). | 1.25h | 4.1 |
| 4.3 | **Provider-agnostic LLM abstraction (`src/smartdialer/agentic/llm_client.py`).** Clean adapter supporting `LLM_PROVIDER=anthropic|openai|deterministic` (`ANTHROPIC_MODEL`, `OPENAI_MODEL`), strict timeout (`15s`), retry cap (`1`), token & latency accounting, Pydantic structured output parsing (`InvestigationReport`), **strict fallback** to deterministic synthesizer on missing API key, timeout, HTTP 429/5xx, or invalid JSON schema. | 1.5h | 4.1 |
| 4.4 | **Read-only bounded tools (`src/smartdialer/agentic/tools.py`).** Define 6 strictly read-only tools wrapping existing services (**no PII, no write sessions, no provider/allocator imports!**):<br>1. `get_campaign_telemetry(campaign_id)` → `ReadOnlyTelemetryService`<br>2. `run_deterministic_supervisors(campaign_id)` → existing 5 `ISupervisoryAgent`s<br>3. `get_reconciliation_worklist(campaign_id)` → unresolved/quarantined calls (masked IDs only)<br>4. `get_provider_health()` → latencies, error rates, circuit states<br>5. `get_ml_drift_report(campaign_id)` → Day 3 `/api/ml/drift` service<br>6. `get_prior_investigations(thread_id, limit=5)` → persistent context from `agent_investigations`. | 1.5h | 4.2 |
| 4.5 | **Real LangGraph `StateGraph` (`src/smartdialer/agentic/{state,prompts,graph,checkpointer}.py`).** Build a multi-node cyclic/conditional graph:<br>`gather_telemetry` → `run_rule_checks` → `plan_and_call_tools` (conditional tool loop capped at `max_steps=4` to prevent runaway costs!) → `synthesize_report` (structured `InvestigationReport` via LLM or deterministic fallback) → `validate_guardrails` (verifies: all `referenced_call_ids` actually exist in tool outputs — **catches hallucinated IDs!**, zero PII patterns/phone numbers, `is_executable=False`) → `route_risk` (`LOW` → `auto_triage_node`, `MEDIUM/HIGH/CRITICAL` → `escalate_hitl_node` creating a `PENDING` row in `approval_requests` — wired to Slack on Day 5). Persist thread state via checkpointer keyed by `campaign_{id}` so follow-up sweeps remember prior context! | 2.5h | 4.2, 4.3, 4.4 |
| 4.6 | **LangFuse observability wrapper (`src/smartdialer/agentic/langfuse_tracer.py`).** Wrap graph execution, LLM calls, tool invocations, guardrail checks, latency, token usage, fallback events, and errors with LangFuse traces (`trace_id` saved in `agent_investigations.langfuse_trace_id` for direct UI links on Day 5!). Expose `record_feedback(trace_id, score, comment)` used on Day 5 when humans approve/reject escalations. **Gracefully no-op** if `LANGFUSE_PUBLIC_KEY` is unset or LangFuse Cloud is unreachable (zero exceptions leaked!). | 1.0h | 4.5 |
| 4.7 | **Wire Agentic API & Worker sweep.** Create `src/smartdialer/api/routers/agentic.py` (`POST /api/agentic/investigate` — triggers bounded read-only investigation, supervisor/admin role; `GET /api/agentic/investigations`; `GET /api/agentic/investigations/{id}`; `GET /api/agentic/status` — provider, fallback rate, LangFuse status, eval summary). Add periodic bounded sweep hook in `src/smartdialer/worker.py` (configurable via `ENABLE_AGENT_SWEEP=true`, default interval `60s`, isolated in `try/except` so agent crash **never** affects outbox dispatch or recovery!). | 1.0h | 4.5, 4.6 |
| 4.8 | **Automated Golden-Scenario Evaluation Suite (`tests/evals/` + `scripts/run_agent_evals.py`).** Create 18 deterministic golden scenarios covering: nominal healthy campaign (`LOW` → auto-triage), provider circuit OPEN (`HIGH` → escalate), latency spike, `SUBMISSION_UNKNOWN` timeout spike, contradictory late `ANSWERED` (`CRITICAL` → escalate), `AGENT_OCCUPANCY_UNKNOWN` quarantine, ML drift detected (`MEDIUM/HIGH`), safety overdial violation, stale heartbeats, prompt-injection text inside `failure_reason`, hallucinated call-ID guardrail rejection, LLM timeout fallback, missing API key fallback, LangFuse outage tolerance, max-step cap, PII leak scrubber, memory continuity across 2 sweeps, and **AST/reflection zero-bypass proof**. Score: JSON validity, escalation accuracy, hallucination rate (must be `0%`), PII leak rate (must be `0%`), guardrail pass rate (`100%`). Save JSON summary to `tests/evals/latest_report.json` (used by Day 5 UI & CI). | 1.75h | 4.5, 4.6, 4.7 |

---

## 4. Files and Directories

**Created:**
- `alembic/versions/0006_add_agent_and_hitl_tables.py`
- `src/smartdialer/domain/models/agentic.py`
- `src/smartdialer/agentic/{state,llm_client,tools,prompts,checkpointer,langfuse_tracer,graph,service,guardrails}.py`
- `src/smartdialer/api/routers/agentic.py`, `src/smartdialer/api/schemas/agentic.py`
- `scripts/run_agent_evals.py`
- `docs/AGENT_ARCHITECTURE.md`
- `tests/evals/{__init__,golden_scenarios,test_agent_evals,test_agent_zero_bypass}.py`

**Modified:**
- `src/smartdialer/agentic/__init__.py` (keep all existing exports + expose new workflow cleanly!)
- `src/smartdialer/domain/models/__init__.py`
- `src/smartdialer/api/app.py`, `src/smartdialer/api/dependencies.py`, `src/smartdialer/worker.py`
- `src/smartdialer/core/config.py`, `requirements.txt`, `.env.example`
- `src/smartdialer/metrics/registry.py` (`agent_runs_total{mode,disposition}`, `agent_guardrail_blocks_total`, `agent_latency_ms`)

---

## 5. Technology & Dependencies

- `langgraph>=0.2.50`
- `langchain-core>=0.3.20`
- `langchain-openai>=0.2.10`
- `langchain-anthropic>=0.3.0`
- `langfuse>=2.50.0` (note: check v2 vs v3 SDK API carefully upon install — pin exact major version!)

---

## 6. Dependencies

- Requires Day 3 (`get_ml_drift_report` tool + Docker Python 3.12 environment).
- Day 5's React **AI Agent Investigations** & **Human Approval Queue** views read directly from `agent_investigations` and `approval_requests` created in migration `0006`.

---

## 7. Testing Strategy

- Run `python scripts/run_agent_evals.py` (deterministic mode — works in CI without API keys; optional `--live-llm` flag when user supplies OpenAI/Anthropic key!).
- Verify thresholds: `schema_validity == 100%`, `hallucinated_call_id_rate == 0%`, `pii_leak_rate == 0%`, `escalation_accuracy >= 90%`, `guardrail_enforcement == 100%`.
- Run `pytest tests/evals/ tests/unit/test_supervisory_non_bypassability.py -v`.
- Test **real live LLM trace** (if API key provided by user) + inspect trace inside LangFuse Cloud dashboard.
- Kill/break LangFuse URL & OpenAI/Anthropic key → confirm `worker` & `POST /api/agentic/investigate` still complete cleanly in `DETERMINISTIC_FALLBACK` mode.

---

## 8. Acceptance Criteria

- [ ] Real `langgraph` `StateGraph` executes conditional tool-calling, guardrails, risk routing, and persistent checkpointing.
- [ ] Both OpenAI and Anthropic providers supported via config, with seamless deterministic fallback when unconfigured or failing.
- [ ] Guardrail node catches injected hallucinated call IDs, PII, and prompt-injection attempts.
- [ ] LangFuse traces & tool spans recorded when keys are configured, gracefully no-op otherwise.
- [ ] All 18 golden-scenario evals pass (`0%` hallucination, `0%` PII leak, `100%` zero-bypass).
- [ ] Existing 5 deterministic `ISupervisoryAgent` classes remain unmodified and passing.

---

## 9. Expected Deliverables

- `src/smartdialer/agentic/` LangGraph system + migration `0006`.
- `/api/agentic/*` API + worker periodic investigation sweep.
- `tests/evals/` suite + `scripts/run_agent_evals.py` + `docs/AGENT_ARCHITECTURE.md`.

---

## 10. Risks & Contingency

- **Risk:** LangFuse v3 vs v2 SDK API breaking changes or `pydantic` version conflict → *Mitigation:* Pin exact compatible versions in `requirements.txt` inside the `python:3.12-slim` Docker image **first** (Task 4.1) before writing wrapper code.
- **Risk:** `langgraph-checkpoint-postgres` requires `psycopg` v3 async pool alongside `asyncpg` → *Mitigation:* Either install `psycopg[binary,pool]` cleanly, OR write a clean 80-line SQLAlchemy `BaseCheckpointSaver` / `JsonSerializer` backed by `agent_checkpoints` table reusing the existing `asyncpg`/`aiosqlite` engine (zero extra DB driver!). Decide in Task 4.1 within 20 min.
- **Contingency:** If user has no paid OpenAI/Anthropic key ready on Day 4, finish & verify all 18 evals in deterministic mode + mocked-LLM unit tests, and run 1 live trace test on Day 7 when keys are added.

---

## 11. Git Checkpoints

1. `build(agentic): add langgraph, langchain, and langfuse dependencies`
2. `feat(agentic): add migration 0006 for investigations, checkpoints, and approval queue`
3. `feat(agentic): implement LLM provider abstraction, read-only tools, and LangGraph workflow`
4. `feat(agentic): add LangFuse tracing, /api/agentic router, and worker sweep hook`
5. `test(evals): add 18 golden-scenario evals, guardrail, and zero-bypass tests` → tag **`v0.4.0-agentic`**
