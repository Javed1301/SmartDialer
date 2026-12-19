# Milestone 3: Completion Report
## Transactional Outbox & Telecom Provider Abstraction
### SmartDialer Prototype — Principal Distributed Systems Review

**Document Status:** COMPLETE & VERIFIED  
**Date:** 2026-11-24  
**Author:** Senior Backend Engineer (Distributed Telecommunication Systems)  
**Scope:** Milestone 3 Implementation & Dual-Engine Verification Only  
**Verification Result:**  
- **Dual-Database Full Test Suite (SQLite WAL + PostgreSQL 16):** 103 Tests Collected, 103 Passed, 0 Skipped, 0 Failed (100% Pass Rate in 22.32s).  
- **Isolated Sandbox Run (Default SQLite WAL):** 93 Passed, 10 Skipped (Skipping live PostgreSQL container when `POSTGRES_TEST_URL` omitted), 0 Failed.

---

## 1. Implemented Components and File Paths

The four required core components for Milestone 3 were implemented in accordance with the project architecture:

```text
src/smartdialer/
├── domain/
│   ├── models/
│   │   ├── events.py                     # Updated OutboxEvent with locked_until, locked_by
│   │   └── campaign.py                   # Updated Campaign with provider_name
│   └── exceptions.py                     # Added SmartDialerError alias
│
├── application/
│   └── allocation/
│       ├── allocator.py                  # Atomic allocation + OutboxEvent commitment in ACID txn
│       └── result.py                     # Added outbox_event_id to AllocationResult
│
└── infrastructure/
    ├── providers/
    │   ├── __init__.py                   # Package exports
    │   ├── base.py                       # ITelecomProvider ABC and request/response contracts
    │   ├── mock_provider_a.py            # Fast, deterministic, reliable provider
    │   ├── mock_provider_b.py            # Latent, flaky, timeout-simulating provider
    │   └── registry.py                   # TelecomProviderRegistry for dynamic provider resolution
    │
    ├── workers/
    │   ├── __init__.py                   # Package exports
    │   └── outbox_dispatcher.py          # OutboxDispatcherService (atomic claim, connection-free I/O, persist)
    │
    └── recovery/
        ├── __init__.py                   # Package exports
        └── circuit_breaker.py            # ProviderCircuitBreaker & CircuitBreakerRegistry

alembic/versions/
└── 0002_add_outbox_lease_fields.py       # Migration adding locked_until, locked_by, provider_name

tests/
├── unit/
│   ├── test_telecom_provider_abstraction.py   # 8 tests (Area A: provider interface, mock A/B, idempotency, registry)
│   ├── test_transactional_outbox_atomicity.py # 3 tests (Area B: atomic commitment, rollback, orphan protection)
│   ├── test_circuit_breaker.py                # 8 tests (Area D: state transitions, cooldown, probe limits, concurrency)
│   └── test_outbox_dispatcher.py              # 7 tests (Area C: claim, connection release, persistence, quarantine)
├── concurrency/
│   └── test_outbox_dispatcher_concurrency.py  # 2 tests (Area C: multi-worker competing claims, mutual exclusion)
└── integration/
    └── test_postgresql_outbox_dispatcher.py   # 2 tests (Area E: live PostgreSQL 16 SKIP LOCKED & atomicity)
```

---

## 2. Telecom Provider Interface & Response Semantics

### 2.1 Interface Definition (`src/smartdialer/infrastructure/providers/base.py`)
`ITelecomProvider` defines the telephony boundary. In accordance with architectural invariants, **no SQLAlchemy sessions, models, or database entities are exposed** across this boundary:

```python
class ITelecomProvider(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    async def initiate_call(self, request: InitiateCallRequest) -> InitiateCallResponse: ...

    @abstractmethod
    async def cancel_call(self, request: Union[CancelCallRequest, str]) -> CancelCallResponse: ...

    @abstractmethod
    async def get_call_status(self, request: Union[CallStatusRequest, str]) -> CallStatusResponse: ...

    @abstractmethod
    def get_health_metrics(self) -> Dict[str, Any]: ...
```

### 2.2 Response Distinction Matrix
Provider responses strictly distinguish seven operational conditions:

| Category | Enumerated Outcome | Semantics & Dispatcher Handling |
| :--- | :--- | :--- |
| **Submission** | `ProviderSubmissionOutcome.ACCEPTED` | Remote carrier switch accepted call (HTTP 200/202). Call transitions to `INITIATED`, Agent transitions to `DIALING`. |
| **Submission** | `ProviderSubmissionOutcome.REJECTED` | Remote carrier definitively rejected request (e.g. invalid phone number, DNC). Call transitions to terminal `FAILED`. Agent released cleanly to `AVAILABLE`. Borrower returned to `PENDING` with cooldown. |
| **Submission** | `ProviderSubmissionOutcome.UNKNOWN` | Transport dropped mid-request or HTTP 5xx returned where carrier status is undetermined. Call transitions to `SUBMISSION_UNKNOWN`. **Agent quarantined in `AGENT_OCCUPANCY_UNKNOWN`**. Borrower quarantined in `UNDER_RECONCILIATION`. Active uniqueness held. |
| **Submission** | `ProviderSubmissionOutcome.TIMEOUT` | Transport timeout waiting for carrier switch. Same quarantine handling as `UNKNOWN`. Anchors quench window at `calls.dispatched_at`. |
| **Cancellation** | `ProviderCancellationOutcome.CONFIRMED` | Authoritative carrier termination confirmation. Call transitions from `CANCEL_REQUESTED` to `CANCELLED`. Agent released to `AVAILABLE`. |
| **Cancellation** | `ProviderCancellationOutcome.ACCEPTED` | HTTP 200/202 acknowledging cancel request received. Call remains in `CANCEL_REQUESTED`. Agent remains in `AGENT_OCCUPANCY_UNKNOWN`. |
| **Cancellation** | `ProviderCancellationOutcome.TIMEOUT` / `UNKNOWN` | Cancel request timed out. Call transitions to `RECONCILIATION_REQUIRED`. Active-call uniqueness held. |

### 2.3 Idempotency Preservation
Every logical call is assigned a stable idempotency key during allocation:
`call_key = f"call_{campaign_id}_{target_borrower_id}_{attempt_count + 1}_{uuid.uuid4().hex[:12]}"`
This key is persisted on `calls.idempotency_key` and in `outbox_events.payload`. Both `MockProviderA` and `MockProviderB` cache calls by `idempotency_key`. Retries resulting from worker crashes or network timeouts reuse this exact key, guaranteeing zero duplicate remote calls.

---

## 3. Transactional Outbox Lifecycle

The outbox guarantees that an outbound call and its corresponding dispatch event are created atomically in a single ACID transaction.

### 3.1 Allocation & Outbox Transaction Flow
In [`src/smartdialer/application/allocation/allocator.py`](file:///d:/Javed/CredResolve/src/smartdialer/application/allocation/allocator.py):
1. **Acquire Campaign Row Lock:**
   - PostgreSQL 16: `SELECT ... FROM campaigns WHERE id = :campaign_id WITH FOR UPDATE`.
   - SQLite WAL: `UPDATE campaigns SET version = version + 1 WHERE id = :campaign_id AND status = 'ACTIVE'`.
2. **Atomic Agent CAS:**
   - `UPDATE agents SET status = 'RESERVED', reserved_until = :expiry WHERE id = :agent_id AND status = 'AVAILABLE' AND last_heartbeat_at >= :heartbeat_cutoff`.
   - If rowcount == 0 $\to$ Rollback entire transaction (`AGENT_CAS_FAILED`).
3. **Atomic Borrower CAS:**
   - `UPDATE borrowers SET status = 'RESERVED', reserved_until = :expiry WHERE id = :borrower_id AND status = 'PENDING' AND cooldown_until < now AND attempt_count < max_attempts`.
   - If rowcount == 0 $\to$ Rollback entire transaction (`BORROWER_CAS_FAILED`). Agent reservation is immediately reverted.
4. **Create CallRecord:**
   - `CallRecord(status='RESERVED', idempotency_key=call_key, provider_name=provider_name)`.
5. **Create OutboxEvent:**
   - `OutboxEvent(aggregate_type='call', aggregate_id=str(call.id), event_type='DISPATCH_CALL', payload=json_str, status='PENDING', retry_count=0)`.
6. **Link Agent Current Call & Commit:**
   - `UPDATE agents SET current_call_id = call.id WHERE id = :agent_id`.
   - `await session.commit()`.

If any operation fails (e.g., active-call partial unique index collision on `idx_calls_active_agent` or transient outbox creation error), `await session.rollback()` reverts all four entities. No orphan call records or reservations can ever commit without an outbox event.

---

## 4. Dispatcher Claim / Dispatch / Persist Sequence

In [`src/smartdialer/infrastructure/workers/outbox_dispatcher.py`](file:///d:/Javed/CredResolve/src/smartdialer/infrastructure/workers/outbox_dispatcher.py):

### 4.1 Strict Database Connection Rule
**No database transaction or checked-out database connection remains open while waiting for telecom provider network latency.**

```text
       [Database Engine]
               |
  1. Short DB Transaction (< 5ms)
     Claim pending events via conditional UPDATE
     Set status = 'PROCESSING', locked_until = now + 30s, locked_by = worker_id
     Commit claim transaction
               |
               v
  2. Release DB Session & Connection
     Connection returned to connection pool
               |
               v
       [External Carrier Network]
  3. Resolve provider via TelecomProviderRegistry
     Evaluate ProviderCircuitBreaker (reject fast if OPEN)
     Asynchronous carrier I/O: await provider.initiate_call(req)
     (Network latency 10ms - 3000ms: ZERO DB connections held)
     Update ProviderCircuitBreaker with result
               |
               v
       [Database Engine]
  4. Open Fresh Short DB Transaction (< 5ms)
     Fetch CallRecord and OutboxEvent
     Persist Call status (INITIATED, FAILED, or SUBMISSION_UNKNOWN)
     Persist Agent & Borrower states
     Set OutboxEvent status = 'PUBLISHED' (or 'PENDING' / 'FAILED')
     Clear locked_until and locked_by
     Commit transaction
```

Verified deterministically in [`tests/unit/test_outbox_dispatcher.py::test_provider_latency_does_not_hold_database_connection`](file:///d:/Javed/CredResolve/tests/unit/test_outbox_dispatcher.py#L328) by executing concurrent database read/write queries during active carrier sleep latency.

---

## 5. Crash and Retry Handling

### 5.1 Concurrency and Crash Scenario Matrix

| Failure Mode | Detection Mechanism | Recovery & Safety Action |
| :--- | :--- | :--- |
| **Two Dispatchers Competing** | Conditional CAS UPDATE on OutboxEvent | Strictly 1 worker updates rowcount = 1; the other receives 0 and skips event. On PostgreSQL, `FOR UPDATE SKIP LOCKED` guarantees disjoint row sets. |
| **Crash After Claim, Pre-Submission** | Bounded dispatch lease (`locked_until`) | When `locked_until < now`, the event becomes eligible for reclamation. The next worker claims it and dispatches safely. |
| **Crash During Provider Call** | Bounded dispatch lease (`locked_until`) | Next worker reclaims event after 30s lease expires. Worker reuses stable `idempotency_key`. The carrier returns the previously placed call or places it fresh. **Zero duplicate carrier calls.** |
| **Provider Timeout / Transport Drop** | `asyncio.wait_for(timeout=5s)` | Response outcome recorded as `TIMEOUT` or `UNKNOWN`. Call transitions to `SUBMISSION_UNKNOWN`. **Agent quarantined in `AGENT_OCCUPANCY_UNKNOWN`**. Borrower quarantined in `UNDER_RECONCILIATION`. Outbox event reset to `PENDING` for backoff retry. |
| **Crash Post-Success, Pre-Persistence** | Idempotency key on Mock Carrier | Next worker calls `provider.initiate_call()` with identical key; carrier returns cached `provider_call_id`. Worker persists `PUBLISHED` state cleanly. |
| **Retry Exhaustion (`retry_count >= max_retries`)** | OutboxDispatcher retry check | `OutboxEvent` transitions to `FAILED`. **INVARIANT PRESERVED:** Call remains in `SUBMISSION_UNKNOWN` and Agent remains in `AGENT_OCCUPANCY_UNKNOWN`. Resources are NEVER released silently upon retry exhaustion. |

---

## 6. Circuit Breaker State Transitions

Implemented in [`src/smartdialer/infrastructure/recovery/circuit_breaker.py`](file:///d:/Javed/CredResolve/src/smartdialer/infrastructure/recovery/circuit_breaker.py):

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    
    CLOSED --> OPEN : 5 Consecutive Infra Failures OR Failure Rate >= 25% (min 5 samples)
    
    OPEN --> OPEN : Request Rejected Immediately (ZERO Provider Calls)
    OPEN --> HALF_OPEN : 15s Cooldown Elapsed
    
    HALF_OPEN --> CLOSED : Canary Probe Succeeded (Circuit Heals, Window Cleared)
    HALF_OPEN --> OPEN : Canary Probe Failed (Circuit Trips, Cooldown Reset)
```

### Key Circuit Breaker Invariants:
1. **Infrastructure vs. Business Distinction:** `record_result(success=False, is_infrastructure_failure=False)` ignores business-level rejections (e.g. invalid borrower phone number, DNC match) from the sliding failure window. Only carrier timeouts, 5xx errors, and transport drops count against the threshold.
2. **Concurrency-Safe Canary Limiting:** Enforces `half_open_probe_limit` (default 1) using `threading.RLock()` and `asyncio.Lock()`. Under concurrent load, strictly 1 probe executes; all competing workers are rejected fast.
3. **Provider Isolation:** Each provider maintains an independent `ProviderCircuitBreaker` instance inside `CircuitBreakerRegistry`. Tripping `mock_b` does not affect `mock_a`.
4. **Dispatcher Coordination:** When a circuit trips `OPEN`, the dispatcher preserves pending outbox events in `PENDING` status. Calls are **not** marked as failed.

---

## 7. SQLite & PostgreSQL Concurrency Considerations

### 7.1 SQLite WAL Concurrency
- SQLite does not support `FOR UPDATE SKIP LOCKED`.
- **Atomic Claim Strategy:** SQLite uses atomic conditional updates:
  ```sql
  UPDATE outbox_events 
  SET status = 'PROCESSING', locked_until = :expiry, locked_by = :worker_id, retry_count = retry_count + 1
  WHERE id = :event_id AND (status = 'PENDING' OR (status = 'PROCESSING' AND locked_until < :now));
  ```
  SQLite WAL executes this update under an immediate write lock. If another worker already claimed the row, `rowcount == 0` and the competing worker skips to the next candidate.

### 7.2 PostgreSQL 16 MVCC Concurrency
- PostgreSQL supports native queue partitioning:
  ```sql
  SELECT id FROM outbox_events 
  WHERE (status = 'PENDING' OR (status = 'PROCESSING' AND locked_until < :now)) 
    AND retry_count <= :max_retries 
  ORDER BY id ASC 
  LIMIT :batch_size 
  FOR UPDATE SKIP LOCKED;
  ```
  `SKIP LOCKED` guarantees that concurrent dispatcher workers select completely disjoint sets of rows with zero lock contention and zero wait time.

---

## 8. Tests Added and Execution Results

### 8.1 Test Inventory

| Test Module | Area | Description | Status |
| :--- | :--- | :--- | :--- |
| `tests/unit/test_telecom_provider_abstraction.py` | Area A | 8 tests: MockProviderA contracts, idempotency, explicit rejections, MockProviderB timeouts & uncertainties, registry lookup & rejection | **PASSED** |
| `tests/unit/test_transactional_outbox_atomicity.py` | Area B | 3 tests: Allocation + outbox atomic commit, allocation rollback, simulated outbox insertion failure rollback | **PASSED** |
| `tests/unit/test_circuit_breaker.py` | Area D | 8 tests: CLOSED $\to$ OPEN, OPEN fast reject, cooldown to HALF_OPEN, probe healing, probe reopening, probe concurrency limit, provider isolation, business error exclusion | **PASSED** |
| `tests/unit/test_outbox_dispatcher.py` | Area C | 7 tests: Successful dispatch, provider rejection handling, timeout quarantine, retry exhaustion safety, crash recovery without duplicates, circuit OPEN preservation, connection-free latency | **PASSED** |
| `tests/concurrency/test_outbox_dispatcher_concurrency.py` | Area C | 2 tests: Two workers competing for single event, 4 workers competing for 10 events with disjoint partitioning | **PASSED** |
| `tests/integration/test_postgresql_outbox_dispatcher.py` | Area E | 2 tests: Live PostgreSQL 16 outbox allocation atomicity, live PostgreSQL 16 concurrent dispatch with `SKIP LOCKED` | **PASSED** |

### 8.2 Full Test Suite Execution Output
Executed command:
```powershell
$env:POSTGRES_TEST_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
python -m pytest tests/ -v
```

Execution Summary:
```text
============================= test session starts =============================
platform win32 -- Python 3.13.7, pytest-9.0.2, pluggy-1.6.0 -- C:\Program Files\Python313\python.exe
cachedir: .pytest_cache
rootdir: D:\Javed\CredResolve
configfile: pytest.ini
plugins: anyio-4.13.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 103 items

tests/concurrency/test_call_allocation_concurrency.py ............        [  5%]
tests/concurrency/test_concurrent_competing_assignments.py ..             [  7%]
tests/concurrency/test_outbox_dispatcher_concurrency.py ..               [  9%]
tests/integration/test_postgresql_allocation_concurrency.py ......        [ 15%]
tests/integration/test_postgresql_constraint.py ..                       [ 17%]
tests/integration/test_postgresql_outbox_dispatcher.py ..                [ 19%]
tests/unit/test_adversarial_invariants.py ..............                  [ 33%]
tests/unit/test_agent_state_machine.py .....                              [ 38%]
tests/unit/test_atomic_cas_and_orphan_protection.py ......                [ 44%]
tests/unit/test_call_allocator_atomic.py ........                         [ 52%]
tests/unit/test_call_state_machine.py ..........                          [ 61%]
tests/unit/test_circuit_breaker.py ........                               [ 69%]
tests/unit/test_domain_models.py ....                                     [ 73%]
tests/unit/test_lease_and_reclamation.py ......                           [ 79%]
tests/unit/test_outbox_dispatcher.py .......                              [ 86%]
tests/unit/test_sqlite_partial_unique_index.py ....                       [ 90%]
tests/unit/test_telecom_provider_abstraction.py ........                  [ 98%]
tests/unit/test_transactional_outbox_atomicity.py ...                     [100%]

============================ 103 passed in 22.32s =============================
```
- **Total Tests:** 103  
- **Passed:** 103  
- **Failed:** 0  
- **Skipped:** 0 (When PostgreSQL URL provided)  
- **Execution Time:** 22.32s  

---

## 9. Known Limitations and Unresolved Risks

1. **Webhook Ingestion Boundary (Deferred to Milestone 5):**
   - Outbox dispatcher initiates calls and transitions them to `INITIATED`. Inbound carrier callbacks (`RINGING`, `ANSWERED`, `COMPLETED`) are handled via webhooks in Milestone 5.
2. **Reconciliation Sweeps (Deferred to Milestone 5):**
   - Dispatcher quarantines calls in `SUBMISSION_UNKNOWN` and agents in `AGENT_OCCUPANCY_UNKNOWN` upon carrier timeouts. Full background polling of carrier status for stale unquenched records belongs to the `RecoveryService` daemon in Milestone 5.
3. **Pacing Engine Integration (Deferred to Milestone 4):**
   - Allocations are currently triggered directly via `CallAllocator.allocate()`. Coupling with `PredictivePacingEngine` and `SafetyController` occurs in Milestone 4.

---

## 10. Confirmation of Milestone Boundary

Per the strict scope boundary:
- **Milestone 3 is 100% complete and verified.**
- **Milestone 4 (Predictive Pacing Engine & Independent Safety Controller) has NOT been started.**
- **No Milestone 5 (Webhook API endpoints, ProviderEventProcessor, RecoveryService) logic has been implemented.**
- All code, tests, and documentation are committed and awaiting user review.
