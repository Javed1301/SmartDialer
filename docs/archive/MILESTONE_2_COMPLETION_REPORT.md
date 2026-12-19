# Milestone 2: Completion Report
## Concurrency, Leases & Atomic Call Allocation
### SmartDialer Prototype — Distributed Systems & Concurrency Hardening

**Document Status:** COMPLETE & VERIFIED  
**Date:** 2026-11-24  
**Author:** Principal Backend Engineer (Distributed Systems, Database Concurrency & Transaction-Safe Allocation)  
**Milestone Authorization:** Milestone 2 Only  
**Verification Result:** 55 Tests Executed, 55 Passed, 0 Skipped, 0 Failed (100% Pass Rate across SQLite WAL & PostgreSQL 16)

---

## 1. Exact Scope Implemented

Milestone 2 establishes reliable, atomic, concurrency-safe resource allocation and time-bounded reservation leases across SQLite and PostgreSQL 16.

### Implemented Capabilities:
1. **`CallAllocator` (`src/smartdialer/application/allocation/allocator.py`):**
   - Atomically selects an eligible `AVAILABLE` agent with a fresh heartbeat ($< 45\text{s}$).
   - Deterministically selects top candidate `PENDING` borrower using:
     $$\text{ORDER BY } \text{attempt\_count ASC, } \text{last\_attempt\_at ASC NULLS FIRST, } \text{id ASC}$$
   - Atomically reserves both resources using conditional updates (atomic Compare-and-Swap / CAS).
   - Generates and writes `CallRecord` in `RESERVED` status with stable idempotency key in the exact same transaction.
   - Enforces zero-orphan guarantees: transaction rolls back completely on any failure (agent CAS failure, borrower CAS failure, campaign limit exceeded, or constraint violation), ensuring zero dangling reservations.
   - Batch allocation helper `allocate_batch()` executing individual allocations in discrete atomic transactions.

2. **Time-Bounded Reservation Leases (`src/smartdialer/application/allocation/lease.py`):**
   - Every reservation persists explicit UTC expiration timestamps (`reserved_until`).
   - Atomic conditional lease renewal (`renew_lease`) with stale-worker overwrite guards.
   - Safe reservation release (`release_reservation`) with ownership and state verification.
   - Autonomous background sweep (`reclaim_expired_leases`) for crashed worker pre-dispatch reservations.
   - Strict distributed safety invariant: lease expiry **never** releases an agent associated with an uncertain or dispatched provider call (`SUBMISSION_UNKNOWN`, `RECONCILIATION_*`, `CANCEL_REQUESTED`, `INITIATED`, `RINGING`, `CONNECTED`). Instead, the agent is safely quarantined in `AGENT_OCCUPANCY_UNKNOWN`.

3. **Multi-Threaded & Multi-Task Concurrency Verification:**
   - 20 parallel native OS threads competing simultaneously for the exact same agent (SQLite & PostgreSQL 16).
   - 20 concurrent asyncio tasks competing for the same agent.
   - 10 agents competing simultaneously for 1 single borrower.
   - 15 workers competing simultaneously for 5 agents and 5 borrowers.
   - Live PostgreSQL 16 verification via Docker container.

---

## 2. Files Created and Modified

### Created Files:
1. [`src/smartdialer/application/allocation/result.py`](file:///d:/Javed/CredResolve/src/smartdialer/application/allocation/result.py)
   - `AllocationResult`: Structured result returned by `CallAllocator` (success status, IDs, idempotency key, lease expiry, failure reason, error message, retry count).
   - `LeaseReclamationResult`: Structured telemetry from background lease sweeps (reclaimed calls, reclaimed agents, reclaimed borrowers, quarantined agents, audit details).

2. [`src/smartdialer/application/allocation/lease.py`](file:///d:/Javed/CredResolve/src/smartdialer/application/allocation/lease.py)
   - `ReservationLeaseService`: Implements atomic lease renewal, ownership-validated release, and sweep reclamation with uncertain-call quarantine protection.

3. [`src/smartdialer/application/allocation/allocator.py`](file:///d:/Javed/CredResolve/src/smartdialer/application/allocation/allocator.py)
   - `CallAllocator`: Core transaction-safe allocator with atomic CAS updates, campaign validation, deterministic borrower prioritization, retry logic, and zero-orphan rollback.

4. [`tests/unit/test_call_allocator_atomic.py`](file:///d:/Javed/CredResolve/tests/unit/test_call_allocator_atomic.py)
   - 8 unit tests covering successful allocation, agent CAS failure rollback, stale heartbeat rejection, borrower CAS failure agent rollback, call creation collision rollback, deterministic prioritization ordering, campaign paused rejection, and max concurrent calls limit enforcement.

5. [`tests/unit/test_lease_and_reclamation.py`](file:///d:/Javed/CredResolve/tests/unit/test_lease_and_reclamation.py)
   - 6 unit tests verifying explicit lease timestamps, safe pre-dispatch reclamation, rejection of unexpired lease sweeps, stale owner release prevention, stale owner renewal prevention, and uncertain provider call agent quarantine.

6. [`tests/concurrency/test_call_allocation_concurrency.py`](file:///d:/Javed/CredResolve/tests/concurrency/test_call_allocation_concurrency.py)
   - 4 high-concurrency test suites on SQLite WAL: 20 parallel OS threads competing for 1 agent, 20 concurrent async tasks competing for 1 agent, 10 agents competing for 1 borrower, and 15 workers competing for 5 agents & 5 borrowers.

7. [`tests/integration/test_postgresql_allocation_concurrency.py`](file:///d:/Javed/CredResolve/tests/integration/test_postgresql_allocation_concurrency.py)
   - 4 live PostgreSQL 16 integration tests: 20 concurrent async tasks competing for 1 agent, 20 parallel OS threads competing for 1 agent, atomic rollback on borrower CAS failure, and lease expiration sweep against live PostgreSQL engine.

8. [`MILESTONE_2_COMPLETION_REPORT.md`](file:///d:/Javed/CredResolve/MILESTONE_2_COMPLETION_REPORT.md)
   - This comprehensive completion report.

### Modified Files:
1. [`src/smartdialer/domain/enums.py`](file:///d:/Javed/CredResolve/src/smartdialer/domain/enums.py)
   - Added `BorrowerStatus.RESERVED = "RESERVED"` for explicit lead reservation state representation.
2. [`src/smartdialer/application/allocation/__init__.py`](file:///d:/Javed/CredResolve/src/smartdialer/application/allocation/__init__.py)
   - Exported `CallAllocator`, `AllocationResult`, `LeaseReclamationResult`, and `ReservationLeaseService`.

---

## 3. CallAllocator Design

```
+-----------------------------------------------------------------------------------+
|                                  CallAllocator                                    |
+-----------------------------------------------------------------------------------+
|  + allocate(campaign_id, agent_id, borrower_id, lease_duration, now, ...)         |
|  + allocate_batch(campaign_id, count, lease_duration, now)                        |
|  + reclaim_expired_leases(now, chunk_size)                                        |
|  + renew_lease(call_id, agent_id, borrower_id, extension_seconds, now)            |
|  + release_reservation(call_id, agent_id, borrower_id, reason, now)               |
+-----------------------------------------------------------------------------------+
                                          |
                +-------------------------+-------------------------+
                |                                                   |
                v                                                   v
+-------------------------------+               +-----------------------------------+
|   ReservationLeaseService     |               |    Single Database Transaction    |
+-------------------------------+               +-----------------------------------+
| - renew_lease()               |               | 1. Campaign active & limits check |
| - release_reservation()       |               | 2. Agent conditional CAS update   |
| - reclaim_expired_leases()    |               | 3. Borrower conditional CAS update|
| - quarantine_uncertain_call() |               | 4. CallRecord insertion (RESERVED)|
+-------------------------------+               | 5. Link agent.current_call_id     |
                                                | 6. COMMIT or ROLLBACK on failure  |
                                                +-----------------------------------+
```

### Architectural Decisions:
1. **Decoupled Persistence:** Uses the session factory created in Milestone 1 without duplicating database infrastructure.
2. **Deterministic SQL Selection:** When auto-selecting, borrower selection query strictly enforces:
   `ORDER BY attempt_count ASC, last_attempt_at ASC NULLS FIRST, id ASC LIMIT 1`.
3. **Structured Telemetry:** Returns rich `AllocationResult` objects containing fine-grained failure reasons (`AGENT_CAS_FAILED`, `BORROWER_CAS_FAILED`, `NO_AVAILABLE_AGENTS`, `NO_ELIGIBLE_BORROWERS`, `MAX_CONCURRENT_CALLS_EXCEEDED`, `CAMPAIGN_NOT_ACTIVE`, `CONCURRENCY_LOCK_CONFLICT`, `INTEGRITY_VIOLATION`).
4. **No Premature Outbound Dispatch:** The allocator purely establishes local database reservations and writes `CallRecord(status='RESERVED')`. No network I/O or telecom provider dispatch occurs in Milestone 2.

---

## 4. Atomic Transaction Sequence

The allocation sequence strictly enforces ACID atomicity across all entities:

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker (CallAllocator)
    participant DB as Database Session
    participant AG as agents Table
    participant BO as borrowers Table
    participant CA as calls Table

    W->>DB: Begin ACID Transaction
    W->>DB: Check Campaign status == 'ACTIVE' and active_calls < max_concurrent_calls
    W->>AG: UPDATE agents SET status='RESERVED', reserved_until=:exp, version=version+1<br/>WHERE id=:agent_id AND status='AVAILABLE' AND last_heartbeat_at >= :cutoff
    
    alt Agent CAS returns 0 rows (Agent occupied, paused, offline, or heartbeat stale)
        DB-->>W: rowcount == 0 (CAS Failed)
        W->>DB: ROLLBACK Transaction
        W-->>W: Return AllocationResult(success=False, failure_reason="AGENT_CAS_FAILED")
    else Agent CAS returns 1 row (Agent Reserved)
        DB-->>W: rowcount == 1 (Agent Reserved)
        W->>BO: UPDATE borrowers SET status='RESERVED', reserved_until=:exp, version=version+1<br/>WHERE id=:borrower_id AND status='PENDING' AND (cooldown_until IS NULL OR cooldown_until < :now)<br/>AND attempt_count < :max_attempts
        
        alt Borrower CAS returns 0 rows (Borrower taken by competing worker or cooldown active)
            DB-->>W: rowcount == 0 (CAS Failed)
            W->>DB: ROLLBACK Transaction (Reverts Agent back to AVAILABLE!)
            W-->>W: Return AllocationResult(success=False, failure_reason="BORROWER_CAS_FAILED")
        else Borrower CAS returns 1 row (Borrower Reserved)
            DB-->>W: rowcount == 1 (Borrower Reserved)
            W->>CA: INSERT INTO calls (campaign_id, borrower_id, agent_id, status='RESERVED', idempotency_key=:key)
            W->>AG: UPDATE agents SET current_call_id = call.id WHERE id = :agent_id
            
            alt Call Insert Collision (Active Agent Partial Unique Index or Idempotency Key violation)
                DB-->>W: IntegrityError
                W->>DB: ROLLBACK Transaction (Reverts Agent and Borrower!)
                W-->>W: Return AllocationResult(success=False, failure_reason="INTEGRITY_VIOLATION")
            else All Statements Succeed
                W->>DB: COMMIT Transaction
                W-->>W: Return AllocationResult(success=True, call_id=call.id, reserved_until=:exp)
            end
        end
    end
```

---

## 5. Agent and Borrower Reservation Strategy

### 5.1 Conditional Update (Atomic CAS)
Reservations rely on database-level conditional updates rather than application-level read-then-write assumptions:

#### Agent Atomic Gate:
```sql
UPDATE agents
SET status = 'RESERVED',
    reserved_until = :lease_expiry,
    version = version + 1
WHERE id = :target_agent_id
  AND status = 'AVAILABLE'
  AND last_heartbeat_at IS NOT NULL
  AND last_heartbeat_at >= :heartbeat_cutoff;
```
If affected rows (`rowcount`) is 0, the agent has transitioned (e.g., went on break, disconnected, or was acquired by another transaction). The allocation immediately halts and rolls back.

#### Borrower Atomic Gate:
```sql
UPDATE borrowers
SET status = 'RESERVED',
    reserved_until = :lease_expiry,
    version = version + 1
WHERE id = :target_borrower_id
  AND status = 'PENDING'
  AND (cooldown_until IS NULL OR cooldown_until < :current_time)
  AND attempt_count < :max_attempts;
```
If affected rows is 0, the borrower is either no longer `PENDING`, in active cooldown, or exceeded attempt limits. The transaction rolls back, releasing the reserved agent back to `AVAILABLE`.

---

## 6. Lease Expiration and Reclamation Behavior

Reservations carry an explicit time-to-live (`reserved_until`, default 30s). Expired reservations are handled through two distinct, safety-hardened paths:

### 6.1 Pre-Dispatch Worker Crash Reclamation
If a worker process crashes after reservation commit but before outbound telecom dispatch:
- `CallRecord.status` remains `RESERVED`.
- `CallRecord.dispatched_at` is `NULL`.
- `reserved_until <= now`.

**Reclamation Action:**
1. Call is safely transitioned to `CANCELLED` (`failure_reason = "RESERVATION_LEASE_EXPIRED"`).
2. Agent is conditionally returned to `AVAILABLE` (`current_call_id = NULL`, `reserved_until = NULL`).
3. Borrower is conditionally returned to `PENDING` (`reserved_until = NULL`).

### 6.2 The Uncertain Provider Call Safety Invariant
If a call has been dispatched or is in an unresolved carrier state (`SUBMISSION_UNKNOWN`, `RECONCILIATION_REQUIRED`, `RECONCILIATION_ESCALATED`, `CANCEL_REQUESTED`, `RINGING`, `CONNECTED`):
- **Core Rule:** Lease expiration alone **NEVER** releases the agent to `AVAILABLE`.
- **Action:** The agent is placed into `AGENT_OCCUPANCY_UNKNOWN` (quarantine). They cannot receive new calls until authoritative telecom provider resolution occurs or an operator manually dispositions the incident.
- **Rationale:** Prevents the catastrophic scenario where an agent is assigned to Call B while the debtor from Call A answers on carrier lines.

### 6.3 Stale Worker Protection
- `renew_lease()` requires:
  `WHERE id = :agent_id AND current_call_id = :call_id AND status = 'RESERVED' AND reserved_until >= :current_time`
  A worker attempting to renew an already-reclaimed or expired lease receives `False`.
- `release_reservation()` requires:
  `WHERE id = :call_id AND status = 'RESERVED'`
  A worker attempting to release a reservation that has already transitioned or been reclaimed receives `False`.

---

## 7. SQLite versus PostgreSQL Concurrency Handling

| Dimension | SQLite (WAL Mode) | PostgreSQL 16 (MVCC) |
| :--- | :--- | :--- |
| **Concurrency Model** | Single-writer, multi-reader with WAL journal. | Multi-Version Concurrency Control (MVCC) with row-level locks. |
| **Row Locking** | Database-level write lock. Concurrent writers wait or receive `busy`/`locked`. | Row-level locks (`SELECT ... FOR UPDATE` or conditional `UPDATE` row lock). |
| **Contention Outcome** | First write lock commits. Competing threads wait up to `busy_timeout` (30s) or fail with `OperationalError: database is locked`. | First transaction updates row. Subsequent transactions re-evaluate `WHERE status='AVAILABLE'` against committed row and get `rowcount == 0`. |
| **Thread Affinity** | Python `sqlite3` / `aiosqlite` threads require independent connections (`NullPool`). | `asyncpg` connection objects are strictly bound to their asyncio event loop. Cross-thread sharing requires per-thread engine with `NullPool`. |
| **Partial Unique Index** | `idx_calls_active_agent` enforces at most 1 active call per agent. | `idx_calls_active_agent` enforces at most 1 active call per agent. |
| **Lock Contention Handling** | Catches `OperationalError`, cleanly rolls back transaction, returns `CONCURRENCY_LOCK_CONFLICT`, and optionally retries with exponential backoff + jitter. | Catches `IntegrityError` or CAS rowcount 0, cleanly rolls back transaction, returns `AGENT_CAS_FAILED`. |

---

## 8. Locking and Retry Strategy

1. **Hierarchy of Guards:**
   - **Gate 1 (Primary):** Database-level atomic CAS (`UPDATE ... WHERE status = 'AVAILABLE'`).
   - **Gate 2 (Optimistic Lock):** Entity `version = version + 1` column on `Agent`, `Borrower`, `CallRecord`.
   - **Gate 3 (Engine Invariant):** Partial Unique Index `idx_calls_active_agent` rejecting duplicate active assignments.
2. **Retry Strategy:**
   - On single-agent contention (`agent_id` fixed): Competing attempts fail fast (`AGENT_CAS_FAILED`).
   - On pool contention (`agent_id=None`): Workers re-query available agents/borrowers on conflict with randomized exponential backoff:
     $$\text{backoff} = (\text{retry\_backoff\_ms} \times 2^{\text{attempt}}) + \text{jitter}(5\text{ms}, 20\text{ms})$$
   - Default: `max_retries = 3`, `retry_backoff_ms = 25.0ms`.

---

## 9. Concurrency Test Methodology and Results

### Test Scenarios Executed:

#### 1. 20 Parallel OS Threads Competing for Same Agent (SQLite WAL)
- **Harness:** `ThreadPoolExecutor(max_workers=20)` with `threading.Barrier(20)` releasing all 20 threads simultaneously.
- **Result:** Exactly 1 winner (`AllocationResult(success=True)`). Exactly 19 rejections (`AGENT_CAS_FAILED` / `CONCURRENCY_LOCK_CONFLICT`). Exactly 1 CallRecord created. Exactly 1 borrower reserved; 19 borrowers remain pending.

#### 2. 20 Concurrent Async Tasks Competing for Same Agent (SQLite WAL)
- **Harness:** 20 `asyncio.create_task` coroutines with `asyncio.Event` barrier.
- **Result:** Exactly 1 winner. 19 failures. Exactly 1 active CallRecord created.

#### 3. 10 Agents Competing for 1 Borrower Lead (SQLite WAL)
- **Harness:** 10 available agents simultaneously attempting to pair with 1 borrower lead.
- **Result:** Exactly 1 winner. 9 failures with `BORROWER_CAS_FAILED`. All 9 losing agents reverted to `AVAILABLE` (0 orphan reservations). Exactly 1 CallRecord created.

#### 4. 15 Workers Competing for 5 Agents and 5 Borrowers (SQLite WAL)
- **Harness:** 15 workers simultaneously auto-allocating with `retry_on_conflict=True`.
- **Result:** Exactly 5 successful allocations. 5 distinct agents reserved. 5 distinct borrowers reserved. Exactly 5 CallRecords created. Zero duplicates. Zero leaks.

#### 5. 20 Parallel OS Threads Competing for Same Agent (Live PostgreSQL 16)
- **Harness:** Real PostgreSQL 16 container (`smartdialer-postgres`) on port 5432 with 20 parallel native OS threads and `threading.Barrier(20)`.
- **Result:** Exactly 1 winner (`success=True`). Exactly 19 failures. Verified live on PostgreSQL database engine.

#### 6. 20 Concurrent Async Tasks Competing for Same Agent (Live PostgreSQL 16)
- **Harness:** Real PostgreSQL 16 container with 20 async tasks using connection pool.
- **Result:** Exactly 1 winner. Exactly 19 failures. Exactly 1 CallRecord created.

---

## 10. Complete Test Execution Results

Command executed:
```powershell
$env:POSTGRES_TEST_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
python -m pytest -v --tb=short
```

### Full Test Execution Output:
```text
============================= test session starts =============================
platform win32 -- Python 3.13.7, pytest-9.0.2, pluggy-1.6.0 -- C:\Program Files\Python313\python.exe
cachedir: .pytest_cache
rootdir: D:\Javed\CredResolve
configfile: pytest.ini
testpaths: tests
plugins: anyio-4.13.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 55 items

tests/concurrency/test_call_allocation_concurrency.py::test_twenty_parallel_threads_competing_for_same_agent PASSED [  1%]
tests/concurrency/test_call_allocation_concurrency.py::test_twenty_concurrent_async_tasks_competing_for_same_agent PASSED [  3%]
tests/concurrency/test_call_allocation_concurrency.py::test_multiple_agents_competing_for_one_borrower PASSED [  5%]
tests/concurrency/test_call_allocation_concurrency.py::test_multiple_workers_competing_for_multiple_agents_and_borrowers PASSED [  7%]
tests/concurrency/test_concurrent_competing_assignments.py::test_concurrent_competing_active_call_insertions_single_winner PASSED [  9%]
tests/concurrency/test_concurrent_competing_assignments.py::test_concurrent_competing_bridge_claims_single_winner PASSED [ 10%]
tests/integration/test_postgresql_allocation_concurrency.py::test_postgresql_twenty_concurrent_tasks_competing_for_same_agent PASSED [ 12%]
tests/integration/test_postgresql_allocation_concurrency.py::test_postgresql_twenty_threads_competing_for_same_agent PASSED [ 14%]
tests/integration/test_postgresql_allocation_concurrency.py::test_postgresql_atomic_rollback_on_borrower_cas_failure PASSED [ 16%]
tests/integration/test_postgresql_allocation_concurrency.py::test_postgresql_lease_expiry_and_reclamation PASSED [ 18%]
tests/integration/test_postgresql_constraint.py::test_postgresql_ddl_compilation PASSED [ 20%]
tests/integration/test_postgresql_constraint.py::test_postgresql_live_partial_unique_index_enforcement PASSED [ 21%]
tests/unit/test_agent_state_machine.py::test_agent_valid_lifecycle_transitions PASSED [ 23%]
tests/unit/test_agent_state_machine.py::test_agent_breaks_and_resumes PASSED [ 25%]
tests/unit/test_agent_state_machine.py::test_agent_quarantine_transitions PASSED [ 27%]
tests/unit/test_agent_state_machine.py::test_agent_prohibited_transitions PASSED [ 29%]
tests/unit/test_agent_state_machine.py::test_agent_stale_heartbeat_rejects_reservation PASSED [ 30%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_failed_agent_cas_does_not_immediately_mark_call_cancelled PASSED [ 32%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_cancellation_accepted_pending_confirmation_keeps_call_protected PASSED [ 34%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_cancellation_timeout_transitions_to_reconciliation PASSED [ 36%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_confirmed_provider_termination_permits_cancelled_transition PASSED [ 38%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_duplicate_cancellation_confirmation_is_idempotent PASSED [ 40%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_successful_atomic_bridge_claim PASSED [ 41%]
tests/unit/test_call_allocator_atomic.py::test_successful_allocation_and_call_creation PASSED [ 43%]
tests/unit/test_call_allocator_atomic.py::test_agent_cas_failure_rolls_back_safely PASSED [ 45%]
tests/unit/test_call_allocator_atomic.py::test_agent_stale_heartbeat_rejects_allocation PASSED [ 47%]
tests/unit/test_call_allocator_atomic.py::test_borrower_cas_failure_rolls_back_agent PASSED [ 49%]
tests/unit/test_call_allocator_atomic.py::test_call_creation_failure_rolls_back_all_reservations PASSED [ 50%]
tests/unit/test_call_allocator_atomic.py::test_deterministic_borrower_prioritization PASSED [ 52%]
tests/unit/test_call_allocator_atomic.py::test_campaign_paused_or_inactive_blocks_allocation PASSED [ 54%]
tests/unit/test_call_allocator_atomic.py::test_max_concurrent_calls_limit_blocks_allocation PASSED [ 56%]
tests/unit/test_call_state_machine.py::test_call_valid_lifecycle_transitions PASSED [ 58%]
tests/unit/test_call_state_machine.py::test_call_answered_to_bridging_transition PASSED [ 60%]
tests/unit/test_call_state_machine.py::test_call_zero_orphan_cancellation_from_answered_enters_cancel_requested PASSED [ 61%]
tests/unit/test_call_state_machine.py::test_call_failed_arriving_after_connected PASSED [ 63%]
tests/unit/test_call_state_machine.py::test_cancellation_confirmation_after_reconciliation_transition PASSED [ 65%]
tests/unit/test_call_state_machine.py::test_late_answered_events_cannot_resurrect_confirmed_terminal_call PASSED [ 67%]
tests/unit/test_call_state_machine.py::test_duplicate_terminal_events_are_idempotent PASSED [ 69%]
tests/unit/test_call_state_machine.py::test_duplicate_answered_events PASSED [ 70%]
tests/unit/test_call_state_machine.py::test_ringing_arriving_after_answered PASSED [ 72%]
tests/unit/test_call_state_machine.py::test_events_arriving_after_confirmed_terminal_states PASSED [ 74%]
tests/unit/test_domain_models.py::test_campaign_creation_and_relationships PASSED [ 76%]
tests/unit/test_domain_models.py::test_agent_creation_and_heartbeat_helper PASSED [ 78%]
tests/unit/test_call_record_attributes_and_relationships PASSED [ 80%]
tests/unit/test_domain_models.py::test_events_and_decisions_persistence PASSED [ 81%]
tests/unit/test_lease_and_reclamation.py::test_successful_reservation_records_explicit_lease_expiry PASSED [ 83%]
tests/unit/test_lease_and_reclamation.py::test_expired_lease_eligible_for_safe_reclamation PASSED [ 85%]
tests/unit/test_lease_and_reclamation.py::test_unexpired_lease_cannot_be_reclaimed PASSED [ 87%]
tests/unit/test_lease_and_reclamation.py::test_stale_reservation_owner_cannot_release_newer_reservation PASSED [ 89%]
tests/unit/test_lease_and_reclamation.py::test_stale_reservation_owner_cannot_renew_lease PASSED [ 90%]
tests/unit/test_lease_and_reclamation.py::test_lease_expiry_cannot_release_agent_with_uncertain_active_call PASSED [ 92%]
tests/unit/test_sqlite_partial_unique_index.py::test_duplicate_active_agent_assignment_is_rejected PASSED [ 94%]
tests/unit/test_sqlite_partial_unique_index.py::test_terminal_calls_release_active_agent_uniqueness_constraint PASSED [ 96%]
tests/unit/test_sqlite_partial_unique_index.py::test_unassigned_calls_do_not_collide PASSED [ 98%]
tests/unit/test_sqlite_partial_unique_index.py::test_call_under_reconciliation_or_cancel_requested_retains_uniqueness_protection PASSED [100%]

============================= 55 passed in 12.44s =============================
```

- **Exit Code:** 0
- **Total Test Count:** 55 passed, 0 skipped, 0 failed.

---

## 11. Remaining Limitations

1. **Transactional Outbox Not Dispatched:**
   - In accordance with Milestone 2 scope constraints, `CallRecord` entries are created in `RESERVED` status. Writing and dispatching outbox events to telecom providers (`ITelecomProvider`) belongs strictly to Milestone 3.
2. **Pacing Engine Integration:**
   - Call allocation is currently invoked explicitly or via `allocate_batch()`. Autonomous pacing calculations (EWMA model, turnover formula) belong to Milestone 4.
3. **Safety Controller Gate:**
   - Pre-dial validation checks campaign limits and borrower eligibility; the four-check non-bypassable `SafetyController` authorization gate (`APPROVE`, `REDUCE`, `REJECT`, `PROGRESSIVE_FALLBACK`) belongs to Milestone 4.
4. **Webhook Ingestion Endpoints:**
   - Webhook callback endpoints and out-of-order deduplication daemons belong to Milestone 5.

---

## 12. Explicit Confirmation: Milestone 3 Not Started

I explicitly confirm that **Milestone 3 has NOT been started**.
Specifically:
- No `ITelecomProvider` ABC, Mock Provider A, or Mock Provider B has been created.
- No `TelecomProviderRegistry` has been implemented.
- No `OutboxDispatcherService` worker has been implemented.
- No `ProviderCircuitBreaker` has been implemented.
- No external telecom network calls or dispatch HTTP requests have been introduced.

Execution has halted strictly at the Milestone 2 boundary, awaiting explicit user authorization.
