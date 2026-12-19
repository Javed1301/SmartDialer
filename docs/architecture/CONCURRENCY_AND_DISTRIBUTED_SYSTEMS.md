# Concurrency and Distributed Systems Design
## SmartDialer — Race Condition Mitigations, Locking Strategies & Sequence Flows

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Concurrency Scenarios & Distributed Failure Handling

Assume multiple distributed dialer workers operate against the same campaign simultaneously.

### Scenario 1: Two Workers Reserving the Same Agent
- **The Race:** Worker 1 and Worker 2 both query available agents at $T_0$ and receive Agent 42. Both attempt to assign a call to Agent 42.
- **Why It Happens:** Concurrent reads without row locking or atomic updates.
- **Solution:** 
  1. *PostgreSQL:* `SELECT id FROM agents WHERE status = 'AVAILABLE' AND campaign_id = :id LIMIT 1 FOR UPDATE SKIP LOCKED;`
  2. *SQLite / Atomic Conditional SQL:* 
     ```sql
     UPDATE agents 
     SET status = 'RESERVED', version = version + 1, reserved_until = datetime('now', '+30 seconds')
     WHERE id = :agent_id AND status = 'AVAILABLE';
     ```
- **Guarantees:** Database serializes write locks. Exactly 1 worker gets `rowcount == 1`. The other gets `rowcount == 0` and backs off.

### Scenario 2: Two Workers Reserving the Same Borrower
- **The Race:** Two workers pick the same pending borrower lead simultaneously, causing two simultaneous calls to the same debtor.
- **Solution:** Same `FOR UPDATE SKIP LOCKED` or conditional update pattern:
  ```sql
  UPDATE borrowers 
  SET status = 'RESERVED', version = version + 1
  WHERE id = :borrower_id AND status = 'PENDING' AND (cooldown_until IS NULL OR cooldown_until < datetime('now'));
  ```

### Scenario 3: Duplicate Job Execution
- **The Race:** Background scheduler triggers two dialer cycle tasks simultaneously due to clock drift or slow execution.
- **Solution:** Dynamic worker lease lock in `campaign_locks` table with TTL (10s lease). Only the worker holding the lease executes dialing.

### Scenario 4: Concurrent Campaign Updates
- **The Race:** Supervisor pauses campaign while worker is allocating 20 calls.
- **Solution:** Optimistic locking via `version` column on `campaigns` table. Allocator checks `status == 'ACTIVE'` inside the reservation transaction.

### Scenario 5: Stale Agent Status
- **The Race:** Worker reserves an agent who went on break 10ms prior.
- **Solution:** Agent status transition to `PAUSED` or `OFFLINE` uses atomic conditional update. If status is no longer `AVAILABLE`, allocation update returns 0 affected rows.

### Scenario 6: Worker Crash After Call Initiation
- **The Race:** Worker reserves Agent and Borrower, dispatches call to provider, and crashes before updating DB to `INITIATED`.
- **Solution:** Transactional Outbox pattern guarantees that the reservation and outbox event commit together. If worker crashes, another worker or recovery daemon picks up the outbox event and checks provider status via idempotency key before dispatch.

### Scenario 7: Provider Timeout After Call Initiation
- **The Race:** Outbound call HTTP request times out. Carrier may or may not have placed the call.
- **Solution:** Outbound request includes deterministic `idempotency_key = UUIDv5(call_id, campaign_id)`. Carrier deduplicates if received. Recovery sweep queries provider status API after 60s; if unknown, marks `FAILED` with `NO_PROVIDER_CONFIRMATION`. Never blindly retries.

### Scenario 8: Duplicate Provider Events
- **The Race:** Carrier webhook delivers `ANSWERED` twice due to HTTP retry.
- **Solution:** Unique index on `provider_events(provider_event_id)`. Second delivery violates unique constraint, is trapped, logged, and acknowledged with HTTP 200 `DUPLICATE` without triggering another state transition.

### Scenario 9: Out-of-Order Provider Events
- **The Race:** Due to network packet reordering, carrier delivers `COMPLETED` before `ANSWERED`, or `RINGING` after `ANSWERED`.
- **Solution:** `CallStateMachine` checks ordinal `STATE_RANK`. If `STATE_RANK[incoming] < STATE_RANK[current]`, the event is dropped as stale. If current state is in `TERMINAL_STATES`, all non-terminal events are rejected.

### Scenario 10: Retry Races
- **The Race:** Borrower call fails; two workers attempt to retry immediately.
- **Solution:** Lead update sets `cooldown_until = NOW() + INTERVAL '300 SECONDS'`. Eligible query strictly filters `WHERE cooldown_until < NOW()`.

### Scenario 11: Partial Database Transactions
- **The Race:** Worker updates agent to `RESERVED` but crashes before creating `CallRecord`.
- **Solution:** Atomic ACID transaction block. Both updates occur inside a single SQL transaction; failure rolls back both.

### Scenario 12: Agent Disappearance During Call Setup
- **The Race:** Call is placed; while ringing (20s), the reserved agent closes their browser or loses internet.
- **Solution:** **Zero-Orphan Invariant:** When `ANSWERED` event arrives, system checks if assigned agent is still active. If agent has disconnected (`OFFLINE`), call is **immediately terminated** with reason `SAFETY_ABANDONED_NO_ELIGIBLE_AGENT` and borrower is safely rescheduled. Call NEVER transitions to `CONNECTED`.

---

## 2. Sequence Diagrams

### 2.1 Two Workers Attempting to Reserve Same Agent
```mermaid
sequenceDiagram
    autonumber
    participant W1 as Dialer Worker 1
    participant W2 as Dialer Worker 2
    participant DB as PostgreSQL / SQLite

    Note over W1, W2: Both workers see Agent 42 as AVAILABLE
    par Concurrent Atomic Updates
        W1->>DB: UPDATE agents SET status='RESERVED' WHERE id=42 AND status='AVAILABLE'
        W2->>DB: UPDATE agents SET status='RESERVED' WHERE id=42 AND status='AVAILABLE'
    end
    Note over DB: Database serializes row lock on Agent 42
    DB-->>W1: 1 row affected (RESERVATION GRANTED)
    DB-->>W2: 0 rows affected (RESERVATION DENIED)
    W1->>W1: Proceed with Borrower pairing & Outbox dispatch
    W2->>W2: Back off immediately; query next available agent
```

### 2.2 Worker Crash and Autonomous Recovery
```mermaid
sequenceDiagram
    autonumber
    participant W as Dialer Worker
    participant DB as Database
    participant RS as Recovery Service Daemon
    participant P as Telecom Provider

    W->>DB: Atomic Reservation (Agent=RESERVED, Call=RESERVED, lease=30s)
    Note over W: Worker process CRASHES (Power / OOM / Segfault)
    Note over DB: Agent and Call remain locked in RESERVED state
    Note over RS: 30 seconds elapse; Recovery Service sweep triggers
    RS->>DB: SELECT * FROM calls WHERE status='RESERVED' AND created_at < NOW() - 30s
    DB-->>RS: Call #101 returned (Orphaned Reservation)
    RS->>DB: UPDATE calls SET status='CANCELLED', failure_reason='RECOVERY_WORKER_CRASH' WHERE id=101
    RS->>DB: UPDATE agents SET status='AVAILABLE', current_call_id=NULL WHERE id=Agent_42
    RS->>DB: UPDATE borrowers SET status='PENDING' WHERE id=Borrower_99
    Note over DB: All resources safely unlocked without leak
```

### 2.3 Out-of-Order Provider Event Handling
```mermaid
sequenceDiagram
    autonumber
    participant P as Telecom Provider (Flaky B)
    participant EP as Provider Event Processor
    participant SM as Call State Machine
    participant DB as Database

    P->>EP: Webhook: Call #200 -> COMPLETED (Rank 6)
    EP->>SM: can_transition(RINGING, COMPLETED)?
    SM-->>EP: Allowed (Forward progression)
    EP->>DB: UPDATE calls SET status='COMPLETED' WHERE id=200
    EP-->>P: HTTP 200 OK

    Note over P, EP: Delayed packet arrives out of order
    P->>EP: Delayed Webhook: Call #200 -> ANSWERED (Rank 4)
    EP->>SM: can_transition(COMPLETED, ANSWERED)?
    Note over SM: Check 1: COMPLETED is TERMINAL<br/>Check 2: Rank 4 < Rank 6 (Backward)
    SM-->>EP: Rejected (Stale/OOO Event)
    EP-->>P: HTTP 200 OK (Acknowledged, No DB State Change)
    Note over DB: Call remains COMPLETED; no state corruption
```
