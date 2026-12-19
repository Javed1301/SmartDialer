# Failure Handling and Fault Recovery
## SmartDialer — Fault Tree, Recovery Matrix & Disaster Scenarios

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Core Principles of Telephony Failure Handling

1. **Never Blindly Retry an Unknown Call:** If an outbound call request timed out or an external worker crashed mid-flight, the system must **NEVER** re-dial the borrower immediately. The borrower's phone may already be ringing. Re-dialing risks placing two simultaneous ringing calls to the same debtor.
2. **Post-Commit Dispatch (Outbox):** Database transactions must never encompass external network calls.
3. **Lease-Based Idempotent Sweeps:** All in-flight reservations carry TTL expiration timestamps (`reserved_until`). Deadlocks and crashed workers are autonomously unlocked by background sweeps.
4. **Zero-Orphan Bridge Guard:** A call answered by a borrower is immediately dropped if the agent disconnected while the phone was ringing.

---

## 2. Failure Handling Matrix (12 Scenarios)

| # | Failure Scenario | Initial State | Failure Point | Expected Final State | Automated Recovery Action | Retry Policy | Verification Test |
|---|---|---|---|---|---|---|---|
| **1** | **Worker Crash After Agent Reservation** | Agent `AVAILABLE` | Worker reserves agent, then crashes before pairing borrower. | Agent `AVAILABLE`, Call none. | Recovery sweep detects `reserved_until < NOW()` with no active call. Resets agent to `AVAILABLE`. | Immediate (Agent is free). | `test_stale_agent_reservation_sweep` |
| **2** | **Worker Crash After Borrower Reservation** | Borrower `PENDING` | Worker reserves borrower, crashes before outbox write. | Borrower `PENDING`, Call none. | Recovery sweep resets borrower reservation lease back to `PENDING`. | Rescheduled after 30s. | `test_stale_borrower_reservation_sweep` |
| **3** | **Worker Crash After Provider Call Initiation** | Call `RESERVED` | HTTP request dispatched to provider; worker process killed before handling response. | Call `INITIATED` or `FAILED`. | Outbox Dispatcher detects unacknowledged outbox record. Queries provider using deterministic `idempotency_key`. Reconciles call status to `INITIATED` or `FAILED`. | Idempotent query (No re-dial). | `test_outbox_worker_crash_reconciliation` |
| **4** | **Provider Timeout (Unknown Outcome)** | Call `RESERVED` | HTTP call to carrier times out after 10 seconds. Outcome unknown. | Call `FAILED`. Agent `AVAILABLE`. Borrower `PENDING` with cooldown. | Do not retry call. Mark call `FAILED` with reason `PROVIDER_TIMEOUT_UNKNOWN_OUTCOME`. Release agent immediately. Put borrower in 5-minute cooldown. | Cooldown backoff (No immediate retry). | `test_provider_timeout_unknown_outcome` |
| **5** | **Provider Outage (Consecutive Failures)** | Normal dialing | Provider returns 503 Service Unavailable or timeouts on 5 consecutive calls. | Circuit Breaker `OPEN`. Pacing switches to `PROGRESSIVE_FALLBACK` or `REJECT`. | `ProviderCircuitBreaker` trips to `OPEN`. Safety Controller rejects predictive overdialing. System shifts traffic to Provider A or halts until half-open canary succeeds. | Exponential backoff (15s cool-off window). | `test_circuit_breaker_outage_fallback` |
| **6** | **Agent Disappears Mid-Ring** | Agent `RESERVED`, Call `RINGING` | Agent closes laptop during 20s ringing phase. Borrower picks up (`ANSWERED`). | Call `CANCELLED` (Safety Abandoned). Agent `OFFLINE`. Borrower `PENDING` with cooldown. | **Zero-Orphan Invariant:** Call allocator checks agent heartbeat and status. If agent missing, call is **immediately hung up** and logged as `SAFETY_ABANDONED_NO_ELIGIBLE_AGENT`. | Borrower rescheduled with apologetic backoff. | `test_agent_disconnect_during_ringing` |
| **7** | **Duplicate ANSWERED Webhook** | Call `ANSWERED` | Telecom provider retries HTTP callback; delivers identical `ANSWERED` event twice. | Call remains `ANSWERED`/`CONNECTED`. Single bridge. | Event processor checks `provider_event_id` unique constraint. Duplicate is recognized as no-op; returns HTTP 200 `DUPLICATE`. | N/A (Idempotent acknowledge). | `test_duplicate_answered_webhook_idempotency` |
| **8** | **COMPLETED Arriving Before ANSWERED** | Call `RINGING` | Borrower answers and hangs up in 200ms; carrier sends `COMPLETED` webhook first. | Call `COMPLETED`. Agent released to `AVAILABLE` or `WRAP_UP`. | `CallStateMachine` processes `COMPLETED` (Rank 6). When late `ANSWERED` (Rank 4) arrives, ordinal ranking guard rejects it as stale. Terminal state is immutable. | N/A (Call is complete). | `test_completed_before_answered_ordering` |
| **9** | **RINGING Arriving After COMPLETED** | Call `COMPLETED` | Packet delay causes 180 Ringing webhook to arrive 5 seconds after call ended. | Call remains `COMPLETED`. | Terminal state lock rejects `RINGING`. Call state does not regress. | N/A (Ignored). | `test_late_ringing_after_completed_ignored` |
| **10** | **Duplicate Job Execution** | Campaign `ACTIVE` | Two worker schedulers trigger dialing cycle at exact same second. | Exactly 1 cycle executes. | Campaign distributed lock (`campaign_locks` with 5s lease) prevents concurrent cycle runs. Second worker fails fast. | Ignored (Next scheduled tick). | `test_scheduler_distributed_lock` |
| **11** | **Database Transaction Failure** | Mid-allocation | DB deadlock, serialization error, or connection blip during allocation commit. | DB rolls back completely. Zero partial state. | Python `try/except` captures `SQLAlchemyError`. Transaction cleanly rolls back. Agent and borrower remain untouched. Worker logs warning and retries on next cycle. | Immediate retry on next cycle. | `test_atomic_rollback_on_allocation_error` |
| **12** | **Recovery Worker Crash** | In recovery sweep | Recovery daemon crashes halfway through sweeping stale leases. | Partial sweep committed. Rest swept on next run. | Recovery sweeps process records in small chunked transactions (`LIMIT 50`). Swept records commit independently. Crashed run leaves remaining records for next scheduled sweep tick. | Automatic on next sweep cycle (every 10s). | `test_chunked_recovery_resilience` |
