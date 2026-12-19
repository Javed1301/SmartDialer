# Final Bridge Concurrency, Locking Strategy & Architecture Freeze Report
## SmartDialer Prototype — Final Pre-Implementation Execution Contract

**Document Status:** FROZEN & VERIFIED — READY FOR IMPLEMENTATION  
**Audit Standard:** Strict, Adversarial, Zero-Tolerance for Gaps  
**Date:** 2026-11-24  
**Author:** Principal Backend Architect & Distributed Systems Reviewer  

---

## 1. Executive Summary & Review Purpose

This document finalizes the Phase 2.0 implementation contract by resolving technical invariants surrounding:
1. **ANSWERED-to-BRIDGING State Transition & Atomicity**
2. **Dual-Database One-Active-Call-Per-Agent Partial Unique Index**
3. **Bridge Operation Recovery & Unknown Carrier Outcome Guarantees**
4. **Locking Strategy & Contention Handling**

### Final Implementation Readiness Verdict:
$$\mathbf{READY \; FOR \; IMPLEMENTATION}$$

---

## 2. Technical Invariant Analysis & Refinements

### 2.1 ANSWERED vs BRIDGING Transition Mechanics & Atomic CAS Invariant
- **The Transition Logic:**
  - An incoming webhook `event_type = 'ANSWERED'` can arrive when the call is in `RINGING`, `INITIATED`, `SUBMISSION_UNKNOWN`, or already marked `ANSWERED`.
  - The atomic CAS in `handle_answered_event` checks:
    ```sql
    UPDATE calls 
    SET status = 'BRIDGING', bridge_lease_expires_at = datetime('now', '+15 seconds'), version = version + 1
    WHERE id = :call_id 
      AND status IN ('RINGING', 'INITIATED', 'SUBMISSION_UNKNOWN', 'ANSWERED') 
      AND agent_id IS NOT NULL
    RETURNING agent_id, provider_call_id, bridge_idempotency_key;
    ```
  - **Single Atomic Transaction:** Both the Call update and the Agent update to `BRIDGING` execute in the **exact same transaction**.
  - **All-or-Nothing Rollback:** If the Agent CAS returns 0 rows (agent disconnected, heartbeat stale, or occupied), the transaction **rolls back immediately**. In a clean separate transaction, the call is cancelled under the Zero-Orphan Rule, and carrier cancellation is dispatched asynchronously post-commit.
  - **Duplicate Webhook Handling:** If a duplicate `ANSWERED` webhook arrives, `status IN (...)` evaluates to false because the call is already `BRIDGING` or `CONNECTED`. The update affects 0 rows and returns an immediate idempotent `ACK` without triggering a second bridge dispatch.

### 2.2 Dual-Database One-Active-Call-Per-Agent Constraint (SQLite & PostgreSQL)
To guarantee that no single agent can ever participate in more than one active call at the database engine level, SmartDialer enforces a **Partial Unique Index** across both supported databases:

#### SQLite Implementation:
```sql
CREATE UNIQUE INDEX idx_calls_active_agent_sqlite ON calls (agent_id)
WHERE status IN ('RESERVED', 'INITIATED', 'SUBMISSION_UNKNOWN', 'RECONCILIATION_REQUIRED', 'RECONCILIATION_ESCALATED', 'RINGING', 'ANSWERED', 'BRIDGING', 'CONNECTED');
```

#### PostgreSQL Implementation:
```sql
CREATE UNIQUE INDEX idx_calls_active_agent_pg ON calls (agent_id)
WHERE status IN ('RESERVED', 'INITIATED', 'SUBMISSION_UNKNOWN', 'RECONCILIATION_REQUIRED', 'RECONCILIATION_ESCALATED', 'RINGING', 'ANSWERED', 'BRIDGING', 'CONNECTED');
```

- **Guarantees:**
  1. Prevents any worker from inserting or updating an agent into a second active call. The database engine raises an immediate `IntegrityError`.
  2. As soon as a call enters terminal status (`COMPLETED`, `FAILED`, `CANCELLED`), it drops out of the partial index, cleanly allowing the agent to take subsequent calls.
  3. Complements and enforces the application-level CAS checks.

### 2.3 Bridge Operation Recovery & Unknown Carrier Outcome Handling
- **Stable Persisted Identifier:** `bridge_idempotency_key` is generated and committed in Step 2 into `calls.bridge_idempotency_key`. Recovery daemons read this exact persisted key. They **NEVER** generate a new key on retry.
- **Provider Bridge Idempotency Guarantees:**
  - *Mock Provider A & B:* Support native bridge idempotency. Submitting `bridge_call(..., bridge_idempotency_key=k)` a second time returns `true` (success) without repeating audio leg setup.
  - *Third-Party Carrier Caveat:* If a carrier does not support bridge idempotency, calling `bridge_call` twice may fail with `ALREADY_BRIDGED`. The adapter normalizes this error into `SUCCESS`.
- **The Blind Retry Prohibition Invariant:**
  - If a carrier status query times out during bridge recovery, **lease expiration alone NEVER authorizes a blind retry or unlinking of resources**.
  - The call remains in `BRIDGING` (or transitions to `RECONCILIATION_ESCALATED`).
  - The agent remains in `BRIDGING` / `AGENT_OCCUPANCY_UNKNOWN`.
  - Both resources remain quarantined until authoritative resolution occurs.

---

## 3. Pre-Implementation Test Specifications (Final Verification Contract)

1. `test_concurrent_calls_competing_for_same_agent_strictly_single_winner`: Two distinct calls attempt to claim the same agent simultaneously $\to$ exactly 1 succeeds, 1 rolls back to Zero-Orphan cancellation.
2. `test_sqlite_partial_unique_index_blocks_dual_active_calls`: Attempt to assign Agent 1 to Call B while Call A is `CONNECTED`. Assert SQLite raises `IntegrityError`. Set Call A to `COMPLETED`; assert Call B now succeeds.
3. `test_failed_agent_cas_atomically_rolls_back_call_cas`: Agent paused while call is ringing $\to$ Call CAS rolls back cleanly.
4. `test_bridge_operation_recovery_reuses_persisted_bridge_key`: Recovery daemon uses identical persisted `bridge_idempotency_key`.
5. `test_unknown_bridge_outcome_holds_quarantine_without_blind_retry`: Carrier timeout during bridge recovery holds both resources quarantined without blind retry.

---

## 4. Final Architecture Freeze Verdict

$$\mathbf{FINAL \; VERDICT: \; READY \; FOR \; IMPLEMENTATION}$$

All specifications are locked. **Zero business logic has been implemented.**

---

> [!IMPORTANT]
> **AWAITING USER AUTHORIZATION TO PROCEED**  
> All pre-implementation audits, concurrency hardening, and safety contracts are complete.  
> 
> **Please reply with "Approve" to begin Milestone 1 (Domain Entities, Models & State Machines).**
