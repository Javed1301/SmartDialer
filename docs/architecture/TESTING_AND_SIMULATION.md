# Testing, Simulation and Scalability Analysis
## SmartDialer — Comprehensive Verification Strategy & 100 to 10,000 Agent Scaling

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Testing Strategy & Test Taxonomy

The system is tested using a multi-tiered verification hierarchy:

```
[ Load & Performance Tests (k6 / In-process Multi-thread Harness) ]
       [ Discrete-Event Simulation (Scenarios A, B, C, D) ]
              [ Fault Injection & Chaos Tests ]
          [ Concurrency & Race Condition Verification ]
      [ Integration Tests (FastAPI / Database / Outbox) ]
  [ Unit Tests (State Machines / Pacing Math / Safety Rules) ]
```

### 1.1 Concurrency & Race Condition Tests
- `test_concurrent_agent_reservation_exclusive`: 20 concurrent threads attempt to reserve the same single `AVAILABLE` agent. Assert exactly 1 succeeds; 19 fail cleanly without deadlock.
- `test_concurrent_borrower_allocation_no_duplicates`: 50 concurrent threads pick from a 50-lead borrower pool. Assert all 50 receive distinct leads; 0 duplicate calls created.

### 1.2 State Machine & Idempotency Tests
- `test_duplicate_answered_webhook_is_idempotent`: Inject identical `provider_event_id` and payload twice. Assert second is acknowledged with HTTP 200 `DUPLICATE` and zero DB side-effects.
- `test_out_of_order_completed_before_answered`: Send `COMPLETED` followed by delayed `ANSWERED`. Assert call remains `COMPLETED` and assigned agent is cleanly freed.

### 1.3 Safety Controller Invariant Tests
- `test_reckless_pacing_proposal_clamped`: Pacing engine proposes 100 calls with 2 available agents. Assert Safety Controller clamps approved calls to safe bound ($3\times$).
- `test_sudden_agent_drop_halts_dialing`: 40% of available agents disappear mid-flight. Assert Safety Controller returns `REJECT` (0 calls).

### 1.4 Failure Injection & Recovery Tests
- `test_worker_crash_stale_reservation_recovery`: Insert reserved agent and call with expired lease. Run `RecoveryService.sweep()`. Assert agent returns to `AVAILABLE` and call is marked `CANCELLED`.
- `test_provider_timeout_unknown_outcome_never_retried`: Simulate timeout during dispatch. Assert call is marked `FAILED` with `NO_PROVIDER_CONFIRMATION` and borrower is put in cooldown (not blindly retried).

---

## 2. Simulation Engine (Scenarios A, B, C, D)

The system embeds an event-driven discrete simulation engine to benchmark dialing modes against the assignment matrix:

| Scenario | Answer Rate | Avg Talk Time | Dialing Mode | Expected Behavior |
|:---:|:---:|:---:|:---:|---|
| **A** | **20%** | **120 sec** | Progressive vs Predictive | Progressive utilization is low (~40%) as agents wait out unanswered rings. Predictive achieves >80% utilization via safe overdialing. |
| **B** | **50%** | **90 sec** | Progressive vs Predictive | Balanced load. Predictive achieves >90% utilization with 0 abandoned calls. |
| **C** | **70%** | **180 sec** | Progressive vs Predictive | High answer rate. Predictive engine automatically moderates proposal close to 1:1; Safety Controller clamps any surges. |
| **D** | **Dynamic (20% $\to$ 80%)** | **Dynamic** | Predictive Adaptive | Tests EWMA agility. Surge to 80% causes immediate Safety Controller throttle (`REDUCE`/`REJECT`) and zero orphan connections. |

### Measurable Telemetry Metrics:
- Agent Utilization ($\% = \text{Talk Time} / \text{Total Shift Time}$).
- Calls Initiated vs Calls Answered vs Calls Connected.
- Abandoned Call Rate ($\% = \text{Answers with No Free Agent} / \text{Total Answers}$). Target: $< 3\%$; Invariant: $0$ orphan bridges.
- Average Call Setup Latency ($T_{\text{setup}}$).
- Safety Decision Distribution (`APPROVE`, `REDUCE`, `REJECT`, `FALLBACK`).

---

## 3. Scalability Analysis: 100 to 10,000 Agents

The assignment asks: *"Assume that the system eventually needs to support: 100 agents > 1,000 agents > 10,000 agents. Tell us what you think will break first. Then tell us how you would fix it. A good answer isn't: 'Add more servers.' We want to know where the bottleneck is and why."*

### 3.1 Tier 1: 100 Agents (~20–40 calls/sec)
- **Profile:** Minimal contention. Sub-millisecond database updates.
- **Bottlenecks:** None. A single SQLite or PostgreSQL instance handles this effortlessly.
- **Architecture:** Local Modular Monolith + In-process worker loops.

### 3.2 Tier 2: 1,000 Agents (~200–500 calls/sec)
- **What Breaks First:** **Database Connection Pool Exhaustion & Row Lock Contention on the `agents` Table.**
- **Why It Breaks:**
  1. Multiple worker threads polling `WHERE status = 'AVAILABLE'` cause page-level write-ahead log (WAL) contention in PostgreSQL/SQLite.
  2. Connection poolers (e.g. SQLAlchemy connection pool) queue incoming requests as worker threads wait for available connections, causing latency spikes from 15ms to 2,000ms+.
- **How to Fix It (Without just "adding servers"):**
  1. **Partitioned Bucketing & `SKIP LOCKED`:**
     Partition the available agent pool into sub-buckets (e.g. by campaign or team hash). Workers fetch mutually exclusive batches:
     ```sql
     SELECT id FROM agents WHERE status = 'AVAILABLE' AND bucket_id = :worker_bucket LIMIT 10 FOR UPDATE SKIP LOCKED;
     ```
  2. **Decouple Outbox Dispatch with Async I/O (Asyncio / Virtual Threads):**
     Ensure no database connection is held while making HTTP provider requests. Outbox events commit in <5ms, freeing connections back to the pool instantly.
  3. **Read Replicas for Pacing Analytics:**
     Move historical EWMA aggregations and supervisor metrics off the primary OLTP database onto an asynchronous read replica.

### 3.3 Tier 3: 10,000 Agents (~2,000–5,000 calls/sec)
- **What Breaks First:** **Outbox Table Sequential Write Contention & Real-time Heartbeat Churn.**
- **Why It Breaks:**
  1. At 10,000 agents sending heartbeats every 15s and 5,000 calls/sec, the primary SQL database handles >15,000 write ops/sec. A relational B-tree index on `outbox_events` and `agents.last_heartbeat_at` becomes a catastrophic hot-spot.
  2. Carrier webhook ingestion floods the HTTP API, overwhelming monolithic application worker threads.
- **How to Fix It:**
  1. **Move Agent State & Heartbeats to an In-Memory Ring (Redis Cluster / Valkey):**
     Offload volatile status tracking (`AVAILABLE`, `RESERVED`, heartbeat pings) to an in-memory key-value store using atomic Lua scripts (`EVAL`) for reservation. Sync final call disposition records to relational storage.
  2. **Kafka / Redpanda Partitioned Log for Outbox & Events:**
     Replace the relational `outbox_events` table with an event streaming log partitioned by `campaign_id`. Workers stream events directly, eliminating database polling entirely.
  3. **Decentralized Safety Ring:**
     Distribute the Safety Controller as a local in-memory token bucket per worker partition, with a global quota coordinator synchronizing available agent headroom over high-speed gRPC.
