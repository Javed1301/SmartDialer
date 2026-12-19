# Recovery Service, Reconciliation & Lease Fencing Architecture

**Document Version:** 1.0.0  
**Date:** 2026-11-25  
**Author:** Software Architecture Team  
**System:** SmartDialer Prototype — Milestone 5  

---

## 1. Overview & Problem Definition

In an asynchronous predictive dialing platform, distributed components (API servers, pacing workers, outbox dispatchers, carrier networks) can crash or pause at arbitrary execution points.

Lease expiration is an advisory signal to **investigate**, not proof that a remote operation stopped or that resources are safe to reclaim. Merely releasing an agent or borrower because a timeout occurred risks creating **duplicate dials**, **double agent bookings**, or **abandoned live audio calls**.

The `RecoveryService` (`src/smartdialer/infrastructure/recovery/recovery_service.py`) operates as a background reconciliation daemon enforcing strict safety boundaries and fencing guarantees across crashes.

```mermaid
flowchart TD
    Start["Recovery Sweep Cycle (run_once)"] --> SweepPreDispatch["1. Sweep Pre-Dispatch Leases (status='RESERVED', dispatched_at IS NULL)"]
    
    SweepPreDispatch --> CheckSubmission{"Provider submission occurred?"}
    CheckSubmission -- No --> ReclaimPreDispatch["Atomic Reclaim: Call -> CANCELLED, Agent -> AVAILABLE, Borrower -> PENDING"]
    CheckSubmission -- Yes (dispatched_at is not null) --> PreservePreDispatch["SAFETY INVARIANT: Do NOT reclaim! Preserve occupancy"]

    ReclaimPreDispatch --> SweepBridges["2. Sweep Expired Bridge Leases (status='BRIDGING')"]
    PreservePreDispatch --> SweepBridges

    SweepBridges --> BridgeSafety{"Bridge lease expired?"}
    BridgeSafety -- Yes --> QuarantineBridge["SAFETY INVARIANT: Call -> RECONCILIATION_REQUIRED, Agent -> AGENT_OCCUPANCY_UNKNOWN, Borrower -> UNDER_RECONCILIATION"]
    BridgeSafety -- No --> ReconcileUncertain["3. Reconcile Uncertain Calls (SUBMISSION_UNKNOWN, CANCEL_REQUESTED, RECONCILIATION_REQUIRED)"]
    QuarantineBridge --> ReconcileUncertain

    ReconcileUncertain --> ClaimFencing["Atomic CAS Claim: recovery_generation + 1, recovery_claimed_by, recovery_lease_expires_at"]
    ClaimFencing --> CloseDB["Close DB Connection (ZERO DB connections held during network I/O)"]
    CloseDB --> QueryCarrier["Query Carrier: provider.get_call_status(idempotency_key, provider_call_id)"]
    
    QueryCarrier --> CheckFencing{"Recheck Fencing Token (generation == claimed_gen)?"}
    CheckFencing -- Stale/Expired --> DiscardStale["Discard Result (Fencing mismatch: newer worker owns call)"]
    CheckFencing -- Token Valid --> EvaluateCarrier{"Carrier Status Response"}

    EvaluateCarrier -- TERMINATED / CONFIRMED_ABSENCE --> FinalizeTerminated["Finalize Call: CANCELLED / FAILED, Release Agent -> AVAILABLE, Borrower -> PENDING/COMPLETED"]
    EvaluateCarrier -- ACTIVE / RINGING / ANSWERED --> UpdateActive["Update Call to active state. Agent & Borrower REMAIN OCCUPIED"]
    EvaluateCarrier -- TIMEOUT / UNKNOWN / INCONCLUSIVE --> EscalateCall["Escalate to RECONCILIATION_ESCALATED. Agent & Borrower REMAIN QUARANTINED"]

    FinalizeTerminated --> SweepOrphans["4. Sweep Orphaned Occupancy (Agent bound to confirmed terminal call)"]
    UpdateActive --> SweepOrphans
    EscalateCall --> SweepOrphans
    DiscardStale --> SweepOrphans
    SweepOrphans --> EndCycle["Cycle Complete (Metrics Recorded)"]
```

---

## 2. Critical Safety Invariants

### 2.1 Protected States
The following states must **NEVER** be treated as ordinary expired reservations:
- `INITIATED`
- `RINGING`
- `ANSWERED`
- `BRIDGING`
- `CONNECTED`
- `SUBMISSION_UNKNOWN`
- `CANCEL_REQUESTED`
- `RECONCILIATION_REQUIRED`
- `RECONCILIATION_ESCALATED`

For all of these states:
1. **Never release the agent to `AVAILABLE` merely because a lease expired.**
2. **Never release the borrower to `PENDING` merely because a lease expired.**
3. **Never mark a call `CANCELLED` without authoritative carrier termination.**
4. **Never blindly resubmit an uncertain provider operation.**
5. **Preserve `AGENT_OCCUPANCY_UNKNOWN` and `UNDER_RECONCILIATION` until conclusive resolution.**
6. **If carrier status lookup is inconclusive or times out, escalate to `RECONCILIATION_ESCALATED` and preserve quarantine.**

---

## 3. Distributed Fencing & Concurrency Control

Recovery workers may overlap, pause during garbage collection, or crash mid-recovery. To prevent zombie recovery workers from overwriting newer state, calls utilize monotonic recovery generation fencing:

### 3.1 Call Record Fencing Schema
```sql
ALTER TABLE calls ADD COLUMN recovery_claimed_by VARCHAR(128);
ALTER TABLE calls ADD COLUMN recovery_lease_expires_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE calls ADD COLUMN recovery_generation INTEGER DEFAULT 0 NOT NULL;
CREATE INDEX idx_calls_recovery_status ON calls (status, recovery_lease_expires_at);
```

### 3.2 Atomic CAS Claim Transaction
```python
claim_stmt = (
    update(CallRecord)
    .where(
        CallRecord.id == call_id,
        CallRecord.status == current_status,
        or_(
            CallRecord.recovery_lease_expires_at.is_(None),
            CallRecord.recovery_lease_expires_at <= current_time,
        ),
    )
    .values(
        recovery_claimed_by=self.worker_id,
        recovery_lease_expires_at=lease_expiry,
        recovery_generation=CallRecord.recovery_generation + 1,
    )
)
```

### 3.3 Connection-Free Carrier Query
Once the claim commits, the database transaction and connection are **immediately closed**. Carrier status queries (`provider.get_call_status`) execute over network I/O with zero open database pool connections.

### 3.4 Fenced Commit Verification
When applying the carrier query result, the worker must re-verify that its claimed generation is still authoritative:
```python
stmt = (
    select(CallRecord)
    .where(
        CallRecord.id == call_id,
        CallRecord.recovery_generation == claimed_gen,
        CallRecord.recovery_claimed_by == self.worker_id,
    )
)
```
If another worker resumed recovery after lease expiration, `recovery_generation` will have incremented. The stale worker's result is cleanly discarded (`stale_fencing_discards += 1`).

---

## 4. Crash-Recovery Scenarios & Resolutions

### Scenario 1: Worker crashes after agent reservation
- **Initial State:** Agent is `RESERVED`, Call is `RESERVED`, Borrower is `RESERVED`. `dispatched_at` is `NULL`.
- **Failure:** Worker process terminates before dispatching to carrier.
- **Lease Expiry:** `Agent.reserved_until` and `Borrower.reserved_until` expire.
- **Recovery Action:** Recovery sweep identifies `dispatched_at IS NULL`. Reclaims reservation atomically: Call -> `CANCELLED`, Agent -> `AVAILABLE`, Borrower -> `PENDING`. Zero duplicate calls.

### Scenario 2: Worker crashes after borrower reservation
- **Initial State:** Borrower is `RESERVED`, provider submission has not occurred.
- **Recovery Action:** Recovery restores borrower to `PENDING` eligibility safely without orphan calls.

### Scenario 3: Worker crashes after provider submission
- **Initial State:** Call is submitted to carrier, but worker crashes before storing carrier response. Call remains in `SUBMISSION_UNKNOWN`.
- **Recovery Action:** Recovery does **not** blindly retry. It queries the carrier using the original stable `idempotency_key`. If carrier reports `ACTIVE`/`RINGING`, call state advances to `RINGING` and occupancy is preserved. If carrier reports `NOT_FOUND` (post quench) or `TERMINATED`, call is transitioned to terminal. If lookup fails or times out, call escalates to `RECONCILIATION_ESCALATED` and remains quarantined.

### Scenario 4: Worker crashes during bridge
- **Initial State:** Call is in `BRIDGING`, agent in `BRIDGING`. Bridge lease expires.
- **Recovery Action:** Bridge operation may have succeeded externally. Recovery **strictly refuses** to free the agent to `AVAILABLE`. Call transitions to `RECONCILIATION_REQUIRED`, agent is quarantined in `AGENT_OCCUPANCY_UNKNOWN`, and borrower is quarantined in `UNDER_RECONCILIATION`.

### Scenario 5: Recovery worker crashes
- **Initial State:** Recovery worker `W1` claims call with lease generation 1 and crashes during network I/O.
- **Recovery Action:** Recovery lease expires. Recovery worker `W2` claims call, incrementing generation to 2. If `W1` revives and attempts to apply a late result, `W1` is rejected by the generation check. The system converges deterministically.
