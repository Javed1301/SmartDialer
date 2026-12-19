# Milestone 1: Safety Correction and Re-Verification Report
## SmartDialer Prototype — Invariant Hardening & State Machine Audit

**Document Status:** COMPLETE & VERIFIED  
**Date:** 2026-11-24  
**Role:** Principal Backend Engineer  
**Milestone:** Milestone 1 (Safety Correction Gate)  

---

## 1. Executive Summary

During safety review of Milestone 1, a critical architectural defect was identified: when an Agent Compare-and-Swap (CAS) operation failed during an `ANSWERED` event, the call was prematurely transitioned to `CANCELLED` prior to receiving authoritative carrier confirmation that the telecom call leg had actually terminated. In real-world telephony, carrier cancellation requests (e.g. HTTP 200/202 from Twilio/carrier APIs) indicate that the cancellation request was queued or accepted, **not** that the borrower handset has hung up. Prematurely marking a call `CANCELLED` would cause the database to drop the call from the active partial unique index, enabling race conditions where an agent or borrower could be assigned to a new call while the old call was still live.

This correction eliminates premature cancellation by:
1. Introducing an explicit, non-terminal `CANCEL_REQUESTED` state.
2. Expanding the database Partial Unique Index predicate across SQLite and PostgreSQL to cover `CANCEL_REQUESTED`, ensuring active-call uniqueness protection is never dropped while carrier outcome remains uncertain.
3. Requiring authoritative carrier confirmation before permitting the terminal `CANCELLED` state.
4. Transitioning cancellation timeouts or unresolvable carrier outcomes to `RECONCILIATION_REQUIRED` rather than releasing resources.
5. Holding agent occupancy safely in quarantine (`AGENT_OCCUPANCY_UNKNOWN`) throughout uncertain cancellation rather than releasing agents to `AVAILABLE`.
6. Making explicit state machine transition graphs authoritative over numeric ordinal ranking, while retaining rank checks to drop out-of-order regressions.

---

## 2. Files Changed or Created

1. [`src/smartdialer/domain/enums.py`](file:///d:/Javed/CredResolve/src/smartdialer/domain/enums.py)
   - Added `CallStatus.CANCEL_REQUESTED`.
   - Added `CancellationOutcome` enum (`CONFIRMED_TERMINATED`, `ACCEPTED_PENDING_CONFIRMATION`, `TIMEOUT`, `UNKNOWN_ERROR`).
   - Updated `ACTIVE_CALL_STATUSES` tuple to include `CANCEL_REQUESTED`.

2. [`src/smartdialer/domain/models/call.py`](file:///d:/Javed/CredResolve/src/smartdialer/domain/models/call.py)
   - Updated `ACTIVE_AGENT_PREDICATE` to dynamically incorporate `CANCEL_REQUESTED` into `idx_calls_active_agent` partial unique index definitions for both SQLite and PostgreSQL.

3. [`alembic/versions/0001_initial_schema.py`](file:///d:/Javed/CredResolve/alembic/versions/0001_initial_schema.py)
   - Updated `ACTIVE_CALL_STATUS_SQL` in the initial migration DDL to include `'CANCEL_REQUESTED'`.

4. [`src/smartdialer/domain/state_machines/call_fsm.py`](file:///d:/Javed/CredResolve/src/smartdialer/domain/state_machines/call_fsm.py)
   - Updated `STATE_RANK` mapping with `CANCEL_REQUESTED: 6`.
   - Updated `VALID_TRANSITIONS` to make explicit transition graphs authoritative.
   - Prohibited direct transition from `ANSWERED` to `CANCELLED`.
   - Added legal transitions: `ANSWERED` $\to$ `CANCEL_REQUESTED`, `CANCEL_REQUESTED` $\to$ `CANCELLED`, `CANCEL_REQUESTED` $\to$ `RECONCILIATION_REQUIRED`, `RECONCILIATION_REQUIRED` $\to$ `CANCELLED`, and `CONNECTED` $\to$ `FAILED`.
   - Preserved duplicate suppression, terminal state immutability, and out-of-order event drops.

5. [`src/smartdialer/domain/services/atomic_claim.py`](file:///d:/Javed/CredResolve/src/smartdialer/domain/services/atomic_claim.py)
   - Rewrote `AtomicBridgeClaimService.execute_bridge_claim` so that failed Agent CAS rolls back Call CAS and transitions the call to `CANCEL_REQUESTED` (not `CANCELLED`).
   - Ensured agent occupancy is quarantined in `AGENT_OCCUPANCY_UNKNOWN` if bound to the call.
   - Added post-commit carrier cancellation handling with 3 explicit branches:
     - `CONFIRMED_TERMINATED`: Transitions call to `CANCELLED` and safely releases quarantined agent to `AVAILABLE`.
     - `ACCEPTED_PENDING_CONFIRMATION`: Call remains in `CANCEL_REQUESTED`, agent remains quarantined.
     - `TIMEOUT` / `UNKNOWN_ERROR`: Call transitions to `RECONCILIATION_REQUIRED`, agent remains quarantined.
   - Added `handle_cancellation_confirmation` and `handle_cancellation_timeout` helper methods.

6. [`tests/unit/test_call_state_machine.py`](file:///d:/Javed/CredResolve/tests/unit/test_call_state_machine.py)
   - Corrected `test_call_zero_orphan_cancellation_from_answered` to `test_call_zero_orphan_cancellation_from_answered_enters_cancel_requested`.
   - Added test `test_call_failed_arriving_after_connected`.
   - Added test `test_cancellation_confirmation_after_reconciliation_transition`.
   - Added test `test_late_answered_events_cannot_resurrect_confirmed_terminal_call`.
   - Added test `test_duplicate_terminal_events_are_idempotent`.
   - Added test `test_duplicate_answered_events`.
   - Added test `test_ringing_arriving_after_answered`.
   - Added test `test_events_arriving_after_confirmed_terminal_states`.

7. [`tests/unit/test_atomic_cas_and_orphan_protection.py`](file:///d:/Javed/CredResolve/tests/unit/test_atomic_cas_and_orphan_protection.py)
   - Added test `test_failed_agent_cas_does_not_immediately_mark_call_cancelled`.
   - Added test `test_cancellation_accepted_pending_confirmation_keeps_call_protected`.
   - Added test `test_cancellation_timeout_transitions_to_reconciliation`.
   - Added test `test_confirmed_provider_termination_permits_cancelled_transition`.
   - Added test `test_duplicate_cancellation_confirmation_is_idempotent`.

8. [`tests/unit/test_sqlite_partial_unique_index.py`](file:///d:/Javed/CredResolve/tests/unit/test_sqlite_partial_unique_index.py)
   - Added test `test_call_under_reconciliation_or_cancel_requested_retains_uniqueness_protection` verifying that `CANCEL_REQUESTED`, `RECONCILIATION_REQUIRED`, and `RECONCILIATION_ESCALATED` strictly block secondary active agent assignments.

9. [`tests/integration/test_postgresql_constraint.py`](file:///d:/Javed/CredResolve/tests/integration/test_postgresql_constraint.py)
   - Updated PostgreSQL DDL compilation assertions to verify the presence of `'CANCEL_REQUESTED'` in the compiled `WHERE` clause.

---

## 3. State Transitions Added or Modified

### `CallStateMachine` Transition Graph Updates

| Source State | Target State | Permitted? | Invariant Enforced |
| :--- | :--- | :--- | :--- |
| `ANSWERED` | `CANCELLED` | **PROHIBITED** | Prohibits premature terminal cancellation without confirmed provider termination. |
| `ANSWERED` | `CANCEL_REQUESTED` | **PERMITTED** | Represents pending cancellation dispatch while holding active uniqueness index. |
| `CANCEL_REQUESTED` | `CANCELLED` | **PERMITTED** | Authoritative carrier termination confirmation received; releases index. |
| `CANCEL_REQUESTED` | `RECONCILIATION_REQUIRED` | **PERMITTED** | Cancellation timed out or outcome unknown; keeps index held for background recovery. |
| `CANCEL_REQUESTED` | `COMPLETED` | **PERMITTED** | Carrier reports call completed normally before cancel request took effect. |
| `CANCEL_REQUESTED` | `FAILED` | **PERMITTED** | Carrier reports call failed / network error. |
| `RECONCILIATION_REQUIRED` | `CANCELLED` | **PERMITTED** | Reconciliation sweep authoritatively confirmed carrier call termination. |
| `CONNECTED` | `FAILED` | **PERMITTED** | Authoritative graph check allows mid-call drop transition. |
| `{COMPLETED, FAILED, CANCELLED}` | *Any state* | **PROHIBITED** | Absorbing terminal immutability; late `ANSWERED` cannot resurrect terminal calls. |

---

## 4. Updated Database Index Predicate

The active-agent partial unique index on table `calls` (`idx_calls_active_agent`) has been updated identically across SQLite and PostgreSQL:

```sql
CREATE UNIQUE INDEX idx_calls_active_agent ON calls (agent_id)
WHERE status IN (
    'RESERVED',
    'INITIATED',
    'SUBMISSION_UNKNOWN',
    'CANCEL_REQUESTED',
    'RECONCILIATION_REQUIRED',
    'RECONCILIATION_ESCALATED',
    'RINGING',
    'ANSWERED',
    'BRIDGING',
    'CONNECTED'
);
```

### Uniqueness Protection Guarantees:
- **During In-Flight Operations:** As long as a call is in `RESERVED`, `INITIATED`, `RINGING`, `ANSWERED`, `BRIDGING`, or `CONNECTED`, the assigned agent cannot be bound to any other call.
- **During Cancellation & Uncertainty:** If cancellation is requested (`CANCEL_REQUESTED`) or carrier outcome is unknown (`SUBMISSION_UNKNOWN`, `RECONCILIATION_REQUIRED`, `RECONCILIATION_ESCALATED`), the index remains strictly held. Competing workers attempting to assign the agent raise an `IntegrityError`.
- **Upon Definite Termination:** Only when the call transitions to an authoritative terminal state (`COMPLETED`, `FAILED`, `CANCELLED`) does the row drop out of the partial index, releasing the agent.

---

## 5. Exact Test Commands, Exit Codes, and Actual Output

### Full Milestone 1 Test Suite Run

```powershell
python -m pytest -v --tb=short
```

### Exit Code
**`0` (Success)**

### Actual Pytest Execution Output
```
============================= test session starts =============================
platform win32 -- Python 3.13.7, pytest-9.0.2, pluggy-1.6.0 -- C:\Program Files\Python313\python.exe
cachedir: .pytest_cache
rootdir: D:\Javed\CredResolve
configfile: pytest.ini
testpaths: tests
plugins: anyio-4.13.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 33 items

tests/concurrency/test_concurrent_competing_assignments.py::test_concurrent_competing_active_call_insertions_single_winner PASSED [  3%]
tests/concurrency/test_concurrent_competing_assignments.py::test_concurrent_competing_bridge_claims_single_winner PASSED [  6%]
tests/integration/test_postgresql_constraint.py::test_postgresql_ddl_compilation PASSED [  9%]
tests/integration/test_postgresql_constraint.py::test_postgresql_live_partial_unique_index_enforcement SKIPPED [ 12%]
tests/unit/test_agent_state_machine.py::test_agent_valid_lifecycle_transitions PASSED [ 15%]
tests/unit/test_agent_state_machine.py::test_agent_breaks_and_resumes PASSED [ 18%]
tests/unit/test_agent_state_machine.py::test_agent_quarantine_transitions PASSED [ 21%]
tests/unit/test_agent_state_machine.py::test_agent_prohibited_transitions PASSED [ 24%]
tests/unit/test_agent_state_machine.py::test_agent_stale_heartbeat_rejects_reservation PASSED [ 27%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_failed_agent_cas_does_not_immediately_mark_call_cancelled PASSED [ 30%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_cancellation_accepted_pending_confirmation_keeps_call_protected PASSED [ 33%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_cancellation_timeout_transitions_to_reconciliation PASSED [ 36%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_confirmed_provider_termination_permits_cancelled_transition PASSED [ 39%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_duplicate_cancellation_confirmation_is_idempotent PASSED [ 42%]
tests/unit/test_atomic_cas_and_orphan_protection.py::test_successful_atomic_bridge_claim PASSED [ 45%]
tests/unit/test_call_state_machine.py::test_call_valid_lifecycle_transitions PASSED [ 48%]
tests/unit/test_call_state_machine.py::test_call_answered_to_bridging_transition PASSED [ 51%]
tests/unit/test_call_state_machine.py::test_call_zero_orphan_cancellation_from_answered_enters_cancel_requested PASSED [ 54%]
tests/unit/test_call_state_machine.py::test_call_failed_arriving_after_connected PASSED [ 57%]
tests/unit/test_call_state_machine.py::test_cancellation_confirmation_after_reconciliation_transition PASSED [ 60%]
tests/unit/test_call_state_machine.py::test_late_answered_events_cannot_resurrect_confirmed_terminal_call PASSED [ 63%]
tests/unit/test_call_state_machine.py::test_duplicate_terminal_events_are_idempotent PASSED [ 66%]
tests/unit/test_call_state_machine.py::test_duplicate_answered_events PASSED [ 69%]
tests/unit/test_call_state_machine.py::test_ringing_arriving_after_answered PASSED [ 72%]
tests/unit/test_call_state_machine.py::test_events_arriving_after_confirmed_terminal_states PASSED [ 75%]
tests/unit/test_domain_models.py::test_campaign_creation_and_relationships PASSED [ 78%]
tests/unit/test_domain_models.py::test_agent_creation_and_heartbeat_helper PASSED [ 81%]
tests/unit/test_domain_models.py::test_call_record_attributes_and_relationships PASSED [ 84%]
tests/unit/test_domain_models.py::test_events_and_decisions_persistence PASSED [ 87%]
tests/unit/test_sqlite_partial_unique_index.py::test_duplicate_active_agent_assignment_is_rejected PASSED [ 90%]
tests/unit/test_sqlite_partial_unique_index.py::test_terminal_calls_release_active_agent_uniqueness_constraint PASSED [ 93%]
tests/unit/test_sqlite_partial_unique_index.py::test_unassigned_calls_do_not_collide PASSED [ 96%]
tests/unit/test_sqlite_partial_unique_index.py::test_call_under_reconciliation_or_cancel_requested_retains_uniqueness_protection PASSED [100%]

======================== 32 passed, 1 skipped in 4.16s ========================
```

---

## 6. Table Count Correction

The previous completion report incorrectly stated that the schema defines seven tables. **The schema defines exactly eight (8) tables**:
1. `campaigns`: Campaign operational configuration and dialing limits.
2. `agents`: Agent state, occupancy, heartbeat, and bridge lease timestamps.
3. `borrowers`: Debtor contact records, attempt counters, and cooldown timestamps.
4. `calls`: Outbound dispatch records, idempotency keys, and active-call uniqueness constraints.
5. `outbox_events`: Transactional outbox records for post-commit dispatch.
6. `provider_events`: Webhook audit trail with unique deduplication on `provider_event_id`.
7. `safety_decisions`: Immutable audit records of Safety Controller evaluations.
8. `pacing_decisions`: Telemetry audit records of Predictive Pacing proposals.

---

## 7. Verification Scope: Verified vs. Unverified Behavior

### Strictly Verified Behavior (Executable Tests Passed):
1. **No Premature Cancellation:** Answered calls with failed agent CAS transition to `CANCEL_REQUESTED`, never directly to `CANCELLED`.
2. **Uncertain State Uniqueness Protection:** Calls in `CANCEL_REQUESTED`, `RECONCILIATION_REQUIRED`, and `RECONCILIATION_ESCALATED` strictly enforce the unique constraint on `agent_id`, preventing any other active call from acquiring the agent.
3. **Confirmed Termination Releases Constraint:** Calls in `COMPLETED`, `FAILED`, and `CANCELLED` release the uniqueness constraint, allowing the agent to be assigned to new calls.
4. **Idempotent Duplicate Protections:** Duplicate `ANSWERED`, duplicate `CANCELLED`, and duplicate terminal events return clean idempotent results without mutating state or re-executing actions.
5. **Monotonic Monotonicity & Out-of-Order Rejection:** `RINGING` events arriving after `ANSWERED` are identified as out-of-order regressions and discarded.
6. **No Terminal Resurrection:** Events (including late `ANSWERED` webhooks) arriving after confirmed terminal status (`COMPLETED`, `FAILED`, `CANCELLED`) are discarded without mutating the terminal status.
7. **Safe Agent Occupancy:** Agents associated with calls undergoing cancellation remain quarantined in `AGENT_OCCUPANCY_UNKNOWN` until termination is confirmed.
8. **High-Contention SQLite Safety:** Under 20 concurrent tasks competing for the same agent, exactly 1 wins; all others fail safely.
9. **PostgreSQL DDL Compilation:** SQLAlchemy PostgreSQL dialect compilation of the partial unique index DDL was directly compiled and verified against the exact expected `WHERE` predicate.

### Explicitly Unverified / Skipped Behavior:
1. **Live PostgreSQL Engine Execution:** `test_postgresql_live_partial_unique_index_enforcement` was **SKIPPED** because no PostgreSQL service is running locally on this Windows workstation. Live PostgreSQL execution remains an integration target runnable via:
   ```powershell
   docker run -d --name smartdialer-pg -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=smartdialer_test postgres:16
   $env:POSTGRES_TEST_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
   python -m pytest tests/integration/test_postgresql_constraint.py
   ```
2. **Milestone 2 Logic:** Outbox worker polling, carrier HTTP dispatching, pacing formulas, safety controller evaluation, and FastAPI HTTP routers are not yet implemented and belong to subsequent milestones.

---

## 8. Conclusion

All safety corrections mandated for Milestone 1 have been implemented and validated with 32 passing tests. The codebase enforces zero premature cancellation and maintains unbroken database-level active agent uniqueness protections.

**Status:** Stopped and awaiting user review before proceeding to Milestone 2.
