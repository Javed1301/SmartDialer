# Architecture Gap and Scope Reconciliation Report
## SmartDialer Prototype — Pre-Implementation Scope Adjustments & Technical Refinements

**Document Target:** Reconciling Architecture Gaps, Eliminating Scope Creep & Refining LLD  
**Date:** 2026-11-24  
**Status:** DRAFT — FOR USER REVIEW  

---

## 1. Identified Architecture Gaps & Proposed Corrections

### Gap 1: Borrower Prioritization Logic Under-Specified
- **Location:** `docs/architecture/LLD.md §2.3` and `HLD.md §5`.
- **Defect:** The assignment specifies that the system must decide *"which borrower to call"*. The current LLD query simply takes `limit(len(agents))` without an explicit `ORDER BY`.
- **Proposed Correction:**
  Specify the exact deterministic lead selection query in `CallAllocator`:
  ```sql
  SELECT * FROM borrowers 
  WHERE campaign_id = :campaign_id 
    AND status = 'PENDING' 
    AND (cooldown_until IS NULL OR cooldown_until < CURRENT_TIMESTAMP)
    AND attempt_count < :max_attempts
  ORDER BY 
    attempt_count ASC, 
    last_attempt_at ASC NULLS FIRST, 
    id ASC
  LIMIT :approved_count;
  ```
  *Rationale:* Prioritizes fresh uncalled leads first, followed by leads with fewest attempts whose cooldown has expired, with deterministic tie-breaking on `id`.

### Gap 2: SQLite Multi-Process Concurrency Safeguards
- **Location:** `docs/architecture/ARCHITECTURE_DECISIONS.md ADR-02` and `CONCURRENCY_AND_DISTRIBUTED_SYSTEMS.md`.
- **Defect:** Running multiple separate OS worker processes simultaneously against a single SQLite file will trigger `sqlite3.OperationalError: database is locked` unless busy-handler timeouts and WAL mode are explicitly configured.
- **Proposed Correction:**
  Add explicit SQLite engine initialization parameters in `src/smartdialer/infrastructure/persistence/`:
  ```python
  @event.listens_for(engine.sync_engine, "connect")
  def set_sqlite_pragma(dbapi_connection, connection_record):
      cursor = dbapi_connection.cursor()
      cursor.execute("PRAGMA journal_mode=WAL")
      cursor.execute("PRAGMA synchronous=NORMAL")
      cursor.execute("PRAGMA busy_timeout=30000") # 30-second busy timeout
      cursor.close()
  ```
  *Rationale:* Guarantees that concurrent workers in local test mode wait up to 30 seconds for writer locks rather than crashing immediately with lock errors.

### Gap 3: Explicit Modeling of ANSWERED $\to$ CONNECTED Agent Re-Verification
- **Location:** `docs/architecture/LLD.md §1.3` and `DATA_MODEL_AND_STATE_MACHINES.md §3`.
- **Defect:** The state machine states that if an agent disappears while the call is ringing, the call must be cancelled on `ANSWERED`. However, the LLD did not specify *which component* performs this check.
- **Proposed Correction:**
  Assign this responsibility explicitly to `ProviderEventProcessor`:
  ```python
  async def handle_answered_event(self, call_id: int):
      call = await self.call_repo.get(call_id)
      agent = await self.agent_repo.get(call.agent_id)
      
      # Strict Zero-Orphan Invariant Check
      if agent is None or agent.status != AgentStatus.DIALING or agent.is_heartbeat_stale():
          await self.call_service.cancel_call(
              call_id, 
              reason="SAFETY_ABANDONED_NO_ELIGIBLE_AGENT_AVAILABLE"
          )
          await self.telemetry.record_compliance_incident(call_id)
          await self.telecom_provider.cancel_call(call.provider_call_id)
          return
          
      await self.call_service.transition_to_connected(call_id)
      await self.agent_service.transition_to_connected(agent.id)
  ```

---

## 2. Scope Creep Removal & De-Scoping Recommendations

To ensure we build a rock-solid, focused SmartDialer prototype tonight that satisfies the assignment without bloat:

| Feature / Component | Initial Architecture Status | Recommended Action | Justification |
|---|---|:---:|---|
| **5 Autonomous Multi-Agent AI System** | Full agentic loop in `AGENTIC_ARCHITECTURE.md` | **DE-SCOPE TO 1 UTILITY** | Demote the 5 AI agents to a single out-of-band `PacingExplainer` helper. Keep all recovery, health checks, and reconciliation strictly in deterministic Python background services. |
| **Microservices / Distributed Message Broker** | Evaluated in ADR-03 | **EXCLUDE** | Monolith is simpler, faster, and avoids distributed transaction overhead. |
| **Complex Machine Learning / Erlang C** | Evaluated in Pacing doc | **EXCLUDE** | EWMA statistical model with turnover haircut is transparent, explainable, and fully compliant with PDF guidelines. |
| **Frontend UI Dashboard** | Mentioned in HLD | **DEFER / EXCLUDE** | Assignment requires backend CLI/API and tests. FastAPI's built-in Swagger UI (`/docs`) provides complete visual interactivity. |

---

## 3. Priority-Ordered Corrections Prior to Implementation Approval

1. **Update `LLD.md`:** Incorporate the deterministic borrower prioritization query (`attempt_count ASC, last_attempt_at ASC NULLS FIRST`).
2. **Update `LLD.md` & `FAILURE_HANDLING.md`:** Clarify that `ProviderEventProcessor` owns the Zero-Orphan verification guard upon `ANSWERED`.
3. **Configure SQLite Pragmas:** Ensure `busy_timeout=30000` and `journal_mode=WAL` are documented in database setup.
4. **Trim Scope in Implementation Plan:** Focus Milestones 1–7 strictly on deterministic backend correctness, concurrency, safety, and simulation scenarios.
