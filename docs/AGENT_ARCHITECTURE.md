# SmartDialer Agentic AI Architecture (LangGraph + LangFuse + Guardrails)

> **Architectural Rule:** `ML predicts -> LangGraph investigates & recommends -> Deterministic SafetyController authorizes -> Backend executes.`  
> Agents hold **zero** operational dispatch authority and **zero** writable call/agent/campaign sessions.

---

## 1. LangGraph Workflow Topology

```mermaid
flowchart LR
    START([Trigger: Manual or Worker Sweep]) --> G[gather_telemetry]
    G --> R[run_rule_checks\n5 Deterministic ISupervisoryAgents]
    R -->|pending_tools & steps < max| T[call_tool\nprovider_health / ml_drift / recon]
    T -->|loop <= 4 steps| T
    T --> S[synthesize_report\nGemini / OpenAI / Anthropic\nor Deterministic Fallback]
    R -->|no tools| S
    S --> V[validate_guardrails\nCall-ID Grounding + PII Scrub + is_executable=False]
    V -->|risk == LOW| A[auto_triage\nCheckpoint & Close]
    V -->|risk >= MEDIUM| H[escalate_hitl\nCheckpoint & Create PENDING Approval]
    A --> END([Persist Investigation])
    H --> END
```

---

## 2. Bounded Read-Only Tools (`src/smartdialer/agentic/tools.py`)
1. `get_campaign_telemetry` — reads `ReadOnlyTelemetryService` (PII-free).
2. `run_deterministic_supervisors` — invokes the 5 preserved deterministic `ISupervisoryAgent` classes.
3. `get_reconciliation_worklist` — returns unresolved/escalated call IDs and sanitized failure reasons.
4. `get_provider_health` — carrier latencies, error rates, and circuit states.
5. `get_ml_drift_report` — live rolling Brier score, calibration gap, and PSI from Day 3 ML monitor.
6. `get_prior_investigations` — loads persistent thread context from `agent_investigations` / `agent_checkpoints`.

---

## 3. Provider Abstraction & Graceful Degradation (`llm_client.py`)
- Configured via `LLM_PROVIDER` (`deterministic | gemini | openai | anthropic`):
  - **Gemini:** `langchain-google-genai` (`gemini-2.5-flash` default)
  - **OpenAI:** `langchain-openai` (`gpt-4o-mini` default)
  - **Anthropic:** `langchain-anthropic` (`claude-3-5-sonnet-latest` default)
- Enforces `15s` timeout, Pydantic structured output (`InvestigationReport`), and **automatic fallback** to `build_deterministic_report()` on missing keys, timeouts, rate limits, or schema errors.

---

## 4. Guardrails & Zero-Bypass Proofs
- **Hallucinated Call-ID Stripping:** Any ID in `referenced_call_ids` not present in fetched tool outputs is stripped and counted in `smartdialer_agent_guardrail_blocks_total`.
- **PII Scrubbing:** Phone numbers are redacted from inputs and outputs; prompt-injection strings in `failure_reason` are neutralized.
- **Non-Executability:** `is_executable` is forced `False` and `action_type` is restricted to a 5-value allowlist.
- **AST & Runtime Proofs:** `tests/evals/test_agent_zero_bypass.py` verifies zero imports or instance references to `CallAllocator`, `OutboxDispatcherService`, `ITelecomProvider`, or `SafetyController`.

---

## 5. LangFuse Observability & Golden Evals
- `LangfuseTracer` logs traces, tool spans, LLM generations, and human approval feedback scores (`1.0` / `0.0`), gracefully no-oping when credentials are unset.
- `scripts/run_agent_evals.py` and `tests/evals/test_agent_evals.py` verify 18 deterministic golden scenarios (`0%` hallucination rate, `0%` PII leak rate, `100%` guardrail enforcement).
