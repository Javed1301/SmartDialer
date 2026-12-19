# SmartDialer Interview Defense & Technical Preparation Guide

> **Authoritative Technical Interview Defense Manual: System Design Deep Dives, Concurrency Walkthroughs, Edge-Case Failure Handling, and Rigorous Architecture Defense**

---

## Guide Overview

This guide prepares the project author to confidently explain, demonstrate, and defend SmartDialer in a technical interview with senior and principal engineers.

Every answer in this guide is grounded directly in the actual source code. It honestly distinguishes implemented capabilities from architectural trade-offs, avoiding exaggerated claims.

---

## Part 1: Original Hiring Assignment Questions (Tech Assignment 2026)

These questions are taken verbatim from pages 9–10 of the original hiring specification.

---

### Question 1: Two workers try to reserve the same agent at exactly the same time. Walk us through what happens.

#### Concise Interview Answer
"In SmartDialer, double-reservation is physically impossible. In PostgreSQL, workers execute `SELECT ... FOR UPDATE SKIP LOCKED`, so Worker 1 locks the agent row while Worker 2 skips it and claims the next available agent. In SQLite, workers execute an atomic Compare-And-Swap (CAS) `UPDATE ... WHERE id = :id AND status = 'AVAILABLE'`. Worker 1 updates the row (`rowcount=1`); Worker 2's update finds 0 rows matching status `AVAILABLE` (`rowcount=0`) and gracefully aborts. As a final safety net, our partial unique index `idx_calls_active_agent` will reject any duplicate active call at the database engine level with a `UniqueViolationError`."

#### Deep Technical Explanation
1. **Locking Layer (PostgreSQL):** In `smartdialer/application/allocation/allocator.py`, the query executes:
   ```sql
   SELECT id FROM agents
   WHERE campaign_id = :cid AND status = 'AVAILABLE' AND last_heartbeat_at > :cutoff
   ORDER BY id ASC LIMIT :batch
   FOR UPDATE SKIP LOCKED;
   ```
   PostgreSQL acquires row-level exclusive locks (`RowExclusiveLock`). The first transaction to reach the engine acquires the lock; the second concurrent transaction skips that row entirely without blocking.
2. **CAS Layer (SQLite Fallback):** If running on SQLite without row-level locks, the update executes:
   ```sql
   UPDATE agents
   SET status = 'RESERVED', reservation_lease_expires_at = :expires_at, version = version + 1
   WHERE id = :agent_id AND status = 'AVAILABLE';
   ```
   The database engine serializes the transaction in WAL mode. The first worker changes `status` to `RESERVED`. When the second worker's query executes, the `WHERE status = 'AVAILABLE'` clause evaluates to false. `cursor.rowcount` returns 0. The allocator catches this, discards the reservation, and does not create an outbox event.
3. **Relational Invariant Protection:**
   Even if an application developer bypassed the allocator logic entirely, the database schema enforces:
   ```sql
   CREATE UNIQUE INDEX idx_calls_active_agent ON calls(agent_id)
   WHERE agent_id IS NOT NULL AND status IN ('RESERVED', 'INITIATED', 'RINGING', 'ANSWERED', 'BRIDGING', 'CONNECTED');
   ```
   The database engine forcibly throws `IntegrityError` if two active calls ever reference the same `agent_id`.

#### Relevant Files & Code
- `src/smartdialer/application/allocation/allocator.py` (`reserve_agent_atomic`, `allocate_batch`)
- `src/smartdialer/domain/models/call.py` (`idx_calls_active_agent`)
- `tests/concurrency/test_call_allocation_concurrency.py`
- `tests/integration/test_postgresql_allocation_concurrency.py`

#### Realistic Failure Scenario
Worker 1 and Worker 2 both receive a batch run command at $T_0$. Both identify Agent 42 as top candidate. Worker 1's CAS commits at $T_0 + 2\text{ms}$. Worker 2's CAS attempts update at $T_0 + 3\text{ms}$, affects 0 rows, logs an allocation conflict, and claims Agent 43 instead. Zero duplicate calls dispatched.

#### Likely Interviewer Follow-Ups & Defensible Answers
- **Follow-up:** *What if Worker 1 reserves the agent but crashes before writing the call record?*  
  **Answer:** "The allocation of the agent, the creation of the `CallRecord`, and the insertion of the `outbox_events` record all occur within the **same single atomic database transaction**. If Worker 1 crashes before `session.commit()`, the database rolls back the transaction entirely. The agent status remains `AVAILABLE`."
- **Follow-up:** *What if the transaction commits, but Worker 1 crashes before calling the telecom provider?*  
  **Answer:** "Worker 1 never calls the telecom provider directly! The transaction commits to the `outbox_events` table. A completely decoupled background daemon (`OutboxDispatcher`) polls and dispatches outbox events. If Worker 1 dies, the outbox record is safely picked up by any other running dispatcher node."

---

### Question 2: Your database says the agent is AVAILABLE, but your cache says RESERVED. Which one wins?

#### Concise Interview Answer
"The **relational database is the sole authoritative source of truth** in SmartDialer; it always wins. Caches are strictly advisory and used only for read telemetry. State-changing operations (such as agent reservation and handset bridging) execute against the database via atomic CAS or `FOR UPDATE` queries. If a cache says `RESERVED`, the allocator still evaluates the database state. If the database row says `AVAILABLE`, the transaction claims it and updates the cache out-of-band."

#### Deep Technical Explanation
In distributed systems, caches (e.g. Redis) are subject to cache invalidation races, eviction delays, and partition drift. If a system allows cache state to gate database transactions without locking, split-brain conditions arise.
SmartDialer intentionally avoids caching mutable allocation state:
1. `CallAllocator` never reads or writes an external cache to determine agent eligibility; it queries the relational database directly.
2. The database employs an explicit monotonic `version` integer column on the `agents` table. Every status transition increments `version`.
3. Read-only supervisory telemetry services read from database snapshots or read replicas, but write operations always terminate at the primary database.

#### Relevant Files & Code
- `src/smartdialer/domain/models/agent.py` (`version`, `status`, `last_heartbeat_at`)
- `src/smartdialer/application/allocation/allocator.py`
- `docs/ADR.md` (ADR-002, ADR-003)

#### Likely Interviewer Follow-Ups & Defensible Answers
- **Follow-up:** *Doesn't hitting the database directly for every reservation kill throughput at 10,000 agents?*  
  **Answer:** "In our load benchmark, SQLite CAS handled 1,000 agents with 42ms allocation latency. For 10,000+ agents in production, we shard campaigns horizontally across independent database clusters or use Redis sorted sets as an advisory indexing filter—but the final atomic transition must remain a conditional database CAS or atomic Lua script to guarantee safety."

---

### Question 3: The provider sends ANSWERED, your worker crashes, and then COMPLETED arrives. What happens?

#### Concise Interview Answer
"The system ends up in a clean, consistent terminal state with zero orphan calls. When the worker processing `ANSWERED` crashes mid-execution, the agent's 30-second reservation lease remains active and the call remains in `RESERVED` or `ANSWERED` status. When `COMPLETED` arrives, our `CallStateMachine` recognizes it as an absorbing terminal state (rank 7) that supersedes all earlier in-flight states. The call transitions to `COMPLETED`, the bound agent's reservation is released back to `AVAILABLE`, and the post-crash recovery daemon cleanses any stale lease."

#### Deep Technical Explanation
1. **Ordinal Progression Rank:** The `CallStateMachine` assigns explicit ranks: `ANSWERED` is rank 4; `COMPLETED` is rank 7.
2. **Terminal State Absorption:** In `CallStateMachine.process_event()`:
   ```python
   if event_status == CallStatus.COMPLETED:
       call.status = CallStatus.COMPLETED.value
       call.completed_at = now
       # Release agent occupancy cleanly
       agent.status = AgentStatus.AVAILABLE.value
   ```
3. **Crash Recovery Sweep:** If `COMPLETED` were delayed or lost, the `RecoveryService` background daemon sweeps calls where `in_flight_duration > DEFAULT_IN_FLIGHT_TIMEOUT_SECONDS` (60s). It contacts the provider API to query the call status. If the carrier reports the call is finished, the recovery daemon transitions the call to `COMPLETED` and releases the agent.

#### Relevant Files & Code
- `src/smartdialer/domain/state_machines/call_fsm.py` (`STATE_RANK`, `process_event`)
- `src/smartdialer/infrastructure/recovery/recovery_service.py` (`reconcile_unresolved_calls`)
- `tests/unit/test_call_state_machine.py`
- `tests/concurrency/test_recovery_and_event_concurrency.py`

#### Likely Interviewer Follow-Ups & Defensible Answers
- **Follow-up:** *What if the worker crashed AFTER bridging the audio to the agent, but before updating the database?*  
  **Answer:** "SmartDialer uses a **Two-Phase Bridge Protocol**. The database status is updated to `BRIDGING` and committed **before** the provider bridge instruction is dispatched. If the worker crashes during the provider bridge call, the call status is `BRIDGING` and the agent is `BRIDGING`. When `COMPLETED` arrives, `CallFSM` allows the direct transition `BRIDGING -> COMPLETED` and releases the agent cleanly."

---

### Question 4: Your model predicted a 70% answer rate. It suddenly drops to 10%. How does the system protect itself?

#### Concise Interview Answer
"The system protects itself through a multi-layered defense:
First, the Pacing Engine uses an Exponentially Weighted Moving Average (EWMA) with $\alpha = 0.1$, rapidly adapting to the downward trend.
Second, as calls fail to connect, ringing in-flight calls accumulate against our hard overdial ceiling ($N_{\text{active}} \le \lfloor N_{\text{agents}} \times 3.0 \rfloor$), causing the Safety Controller to automatically clamp proposals to 0.
Third, if the 30-minute rolling abandonment rate crosses the regulatory ceiling of 3.0%, the Safety Controller rejects all predictive proposals.
Fourth, our supervisory `PacingAnalystAgent` detects the statistical model drift, logs a `CRITICAL` anomaly alert, and triggers an emergency `PROGRESSIVE_FALLBACK`."

#### Deep Technical Explanation
1. **EWMA Response:** `src/smartdialer/application/pacing/ewma.py` updates the dynamic answer rate estimate on every call termination:
   $$\hat{P}_{t} = \alpha \cdot P_{\text{observed}} + (1 - \alpha) \cdot \hat{P}_{t-1}$$
   When answer rates drop, the estimator declines monotonically, immediately increasing the denominator in the pacing formula and reducing suggested calls.
2. **Safety Controller Mathematical Clamp:** Even if the pacing engine proposed 50 calls, the `SafetyController` evaluates:
   $$M_{\text{authorized}} = \max\left(0, \lfloor N_{\text{eligible\_agents}} \times R_{\text{max}} \rfloor - N_{\text{in\_flight}}\right)$$
   With a 10% answer rate, calls remain in `RINGING` status for 20–30 seconds before timing out to `FAILED`. These accumulated ringing calls saturate $N_{\text{in\_flight}}$, forcing $M_{\text{authorized}} = 0$.
3. **Progressive Fallback:** The controller automatically demotes the campaign to `PROGRESSIVE` mode ($1:1$ dialing) until answer rates stabilize.

#### Relevant Files & Code
- `src/smartdialer/application/pacing/ewma.py`
- `src/smartdialer/application/safety/controller.py` (`evaluate_authorization`)
- `src/smartdialer/application/supervision/agents/pacing_analyst.py`
- `tests/unit/test_ewma.py`
- `tests/unit/test_safety_controller.py`

---

### Question 5: We just went from 1,000 to 100,000 agents. What breaks first?

#### Concise Interview Answer
"In our current prototype architecture, **the primary relational database would saturate first**. Specifically:
1. Lock contention and transaction serialization on the `agents` table during atomic batch reservation sweeps.
2. Full-table aggregation queries in the Pacing Engine and Safety Controller scanning 100,000 rows every second to count active states and heartbeats.
3. The single-threaded `OutboxDispatcher` polling loop would fall behind the required dispatch rate of tens of thousands of calls per second.
To scale to 100,000 agents, we would shard campaigns horizontally across dedicated database partitions, offload agent heartbeat tracking to Redis sorted sets, and deploy a distributed worker pool of outbox dispatchers using Kafka or partitioned outbox tables."

#### Deep Technical Explanation
1. **Database Lock Contention:** At 100,000 agents with typical 120s call durations, the dialer must initiate $\sim 1,000$ to $3,000$ calls/second. In PostgreSQL, 1,000 concurrent transactions competing for row locks across the same table causes catastrophic lock manager overhead and WAL write stalls.
2. **Aggregation Latency:** In our Milestone 7 load benchmark, scaling from 100 to 10,000 agents increased pacing evaluation latency from 38ms to 168ms (p95 388ms) because the prototype computes metrics by scanning agent table rows. At 100,000 agents, an unindexed scan takes several seconds, violating our real-time sub-second control loop.
3. **Outbox Polling Bottleneck:** A single outbox dispatcher querying `SELECT ... WHERE status = 'PENDING'` will bottleneck on query execution and serialization.

#### Detailed Production Solution
- **Agent State Sharding:** Split the agent workforce into autonomous Campaign Shards of 1,000 agents each, each with an independent PostgreSQL schema or cluster.
- **In-Memory Heartbeat Ring:** Ingest agent heartbeats via Redis sorted sets (`ZADD agent_heartbeats <timestamp> <agent_id>`). Checking eligible agents is an $O(\log N)$ range query rather than a database table scan.
- **Partitioned Outbox Workers:** Partition `outbox_events` by `campaign_id % NUM_PARTITIONS` and assign dedicated worker pods to each partition.

---

### Question 6: Why did your algorithm decide to initiate 17 calls instead of 10?

#### Concise Interview Answer
"The predictive algorithm never initiates calls on its own—it only proposes them. The engine proposed 17 calls because its statistical formula accounted for:
1. **Available Capacity:** 5 agents are currently `AVAILABLE`.
2. **Imminent Completions:** 3 agents are currently in wrap-up or near the end of their average 90-second talk time ($N_{\text{finishing}} = 3$).
3. **Historical Answer Rate:** The EWMA answer rate is 40% ($P_{\text{ans}} = 0.40$).
4. **Active Ringing Calls:** 3 calls are currently in flight ($N_{\text{ringing}} = 3$).
Using our formula:
$$M_{\text{proposed}} = \left\lfloor \frac{5 + 3}{0.40} \right\rfloor - 3 = \left\lfloor 20 \right\rfloor - 3 = 17 \text{ calls}$$
The proposal was then submitted to the Safety Controller, which verified that 17 calls plus 3 ringing calls (total 20) is within the safety clamp of our 10-agent pool ($10 \times 2.0 = 20$). Every single decision is logged with its exact mathematical parameters for explainability."

#### Deep Technical Explanation
In `src/smartdialer/application/pacing/engine.py` and `smartdialer/application/supervision/explainability/pacing_explainer.py`, every calculation produces an immutable `ExplainablePacingCalculation` record:
```python
{
    "available_agents": 5,
    "finishing_agents": 3,
    "target_connected_capacity": 8,
    "ewma_answer_rate": 0.40,
    "gross_calls_needed": 20,
    "active_ringing_calls": 3,
    "net_calls_proposed": 17,
    "safety_clamp_applied": False,
    "authorized_quota": 17
}
```
This data is exposed through the `/api/supervision/campaigns/{id}` endpoint and Prometheus metrics, allowing compliance officers and engineers to audit the exact math behind every single call batch.

---

### Question 7: What part of your architecture are you least confident about?

#### Concise Interview Answer
"I am least confident about **handling slow, silent network partitions during telecom carrier cancellation**.
Specifically: when the dialer issues a carrier cancel request (`CANCEL_REQUESTED`) because an agent dropped offline while the phone was ringing, our system quarantines the agent and waits for carrier confirmation. If a carrier's cancel API hangs or fails silently without emitting an authoritative completion webhook, our system must rely on a 60-second recovery timeout and periodic status polling to determine whether the borrower was connected.
While this design guarantees 100% compliance safety (the agent is never prematurely released to cause an orphan call), in a severely degraded telecom network, it temporarily reduces agent utilization by keeping agents quarantined until the recovery daemon can prove call termination."

#### Deep Technical Explanation
- Telephony networks are fundamentally heterogeneous. A cancellation request transmitted over SIP `CANCEL` or REST API can race against a user picking up their phone at the local cell tower (`200 OK`).
- RFC 3261 specifies that if `200 OK` crosses paths with `CANCEL`, the call is established. The carrier must issue a subsequent `BYE`.
- If the carrier has an internal outage, that `BYE` event may be delayed by minutes.
- SmartDialer's architectural choice was **conservative safety**: quarantine the agent in `AGENT_OCCUPANCY_UNKNOWN` and escalate to `RECONCILIATION_ESCALATED` after 3 failed reconciliation polls. This prevents compliance violations, but requires operational monitoring under sustained carrier network partitions.

---

### Question 8: Final Assignment Question: How would you build a SmartDialer that gets as much of the utilization benefit of predictive dialing as possible, while retaining the deterministic safety characteristics of progressive dialing?

#### Concise Interview Answer
"We achieve this by combining **statistical predictive pacing with an authoritative 5-point handset bridge gate and transactional outbox quarantine**.
Specifically:
1. **Pacing is Predictive, but Dispatch is Bounded:** The pacing engine predicts call volume using EWMA answer rates and Erlang-C talk-time distributions, getting agents into conversations immediately.
2. **Non-Bypassable Mathematical Safety Clamping:** Predictive proposals are hard-clamped by the Safety Controller against real-time agent heartbeats ($< 45\text{s}$) and strict overdial ratios.
3. **The Progressive Bridge Safety Gate:** Even though calls are dialed predictively, **no call is ever connected to audio without a progressive, atomic 1:1 agent reservation**. When the borrower answers, the system executes an atomic CAS check. If an agent is available, audio is bridged. If the assigned agent disconnected while the phone was ringing, the dialer aborts the bridge instantly and cancels the call.
4. **Relational Invariant Backstop:** A database partial unique index (`idx_calls_active_agent`) physically prohibits more than one active call per agent.
This delivers predictive utilization gains during normal operations while guaranteeing 100% progressive deterministic safety under all failure modes."

---

## Part 2: Core Architectural & Implementation Defense Questions

---

### Question 9: Why did you choose a Progressive Dialer plus a Predictive Pacing Engine?

- **Concise Answer:** "Collections is a safety-critical domain where abandoned calls carry severe regulatory fines under FTC and FCC guidelines. Progressive dialing provides guaranteed safety (0% abandonment) but suffers from high agent idle time. Predictive dialing optimizes agent talk-time by pre-dialing. By designing the system as a Progressive core governed by an independent Predictive Pacing Engine, we obtain the talk-time efficiency of predictive dialing while retaining the fail-safe progressive fallback boundary whenever conditions degrade."
- **Key Files:** `src/smartdialer/domain/enums.py` (`DialingMode`), `src/smartdialer/application/pacing/engine.py`.
- **Follow-up:** *What triggers the switch between modes?*  
  **Answer:** "The campaign dialer can be statically configured in either mode. Furthermore, when in `PREDICTIVE` mode, the Safety Controller automatically forces dynamic `PROGRESSIVE_FALLBACK` if agent drop rate exceeds 30%, carrier error rate exceeds 25%, or rolling abandonment exceeds 3.0%."

---

### Question 10: How does the Safety Controller prevent overdialing?

- **Concise Answer:** "The Safety Controller acts as an independent authorization boundary between the Pacing Engine and the Call Allocator. It queries the live relational database directly to calculate eligible agents (filtering out stale heartbeats $> 45\text{s}$) and active in-flight calls. It mathematically clamps proposed calls using:
$$M_{\text{auth}} = \min\left(M_{\text{proposed}}, \lfloor N_{\text{eligible}} \times \text{MAX\_OVERDIAL\_RATIO} \rfloor - N_{\text{in\_flight}}\right)$$
If the proposal would cause in-flight calls to exceed the allowable ceiling, it reduces or rejects the proposal. The pacing engine has no mechanism to bypass this check."
- **Key Files:** `src/smartdialer/application/safety/controller.py`, `src/smartdialer/application/safety/rules.py`.

---

### Question 11: What happens if a worker crashes after reserving an agent?

- **Concise Answer:** "If a worker crashes after reserving an agent (transitioning them to `RESERVED`), the agent row contains a `reservation_lease_expires_at` timestamp set to 30 seconds into the future. Our background `RecoveryService` daemon runs every 5 seconds. When it detects an agent in `RESERVED` status whose lease has expired without an active initiated call, it automatically cleanses the lease and transitions the agent back to `AVAILABLE`."
- **Key Files:** `src/smartdialer/application/allocation/lease.py`, `src/smartdialer/infrastructure/recovery/recovery_service.py`.

---

### Question 12: What happens if the provider accepts a call but the application crashes before persisting the result?

- **Concise Answer:** "Because we use the Transactional Outbox Pattern, the call was already persisted in the database as `RESERVED` with an outbox event before the provider dispatch was attempted. If the dispatcher receives an HTTP 200/202 from the carrier but crashes before updating the call to `INITIATED`, the call remains in `RESERVED`. When the carrier emits asynchronous lifecycle webhooks (`RINGING` or `ANSWERED`), our `ProviderEventProcessor` matches the call by carrier call ID or metadata, monotonically advances the call status to `RINGING` or `ANSWERED`, and clears the outbox record."
- **Key Files:** `src/smartdialer/infrastructure/workers/outbox_dispatcher.py`, `src/smartdialer/application/events/provider_event_processor.py`.

---

### Question 13: Why do you use a transactional outbox?

- **Concise Answer:** "To decouple database transactions from external telecom network I/O. Remote carrier API calls have tail latencies ranging from 500ms to several seconds. If carrier calls were placed inside database transactions, database connections, locks, and worker threads would remain tied up, rapidly exhausting the database connection pool. With the outbox pattern, database transactions commit in $< 5\text{ms}$. Network dispatches are executed asynchronously by background dispatchers outside of any database transaction."
- **Key Files:** `src/smartdialer/domain/models/outbox.py`, `src/smartdialer/infrastructure/workers/outbox_dispatcher.py`.

---

### Question 14: How do you handle duplicate and out-of-order webhooks?

- **Concise Answer:** "We handle duplicates through database idempotency and out-of-order webhooks through monotonic ordinal state ranking. Inbound webhooks are authenticated via HMAC SHA-256 and inserted into `provider_events` with a composite unique index on `(provider_name, event_id)`. Duplicate webhook deliveries hit the unique constraint and are rejected with HTTP 200 without executing duplicate business logic. For out-of-order delivery (e.g. `COMPLETED` before `RINGING`), the `CallStateMachine` verifies that the incoming event rank is strictly greater than the current call rank. Any event with rank $\le$ current rank is safely discarded."
- **Key Files:** `src/smartdialer/domain/state_machines/call_fsm.py` (`STATE_RANK`), `src/smartdialer/api/routers/webhooks.py`.

---

### Question 15: How do you recover from uncertain provider submissions?

- **Concise Answer:** "When an outbound call dispatch times out at the network layer, we transition the call to `SUBMISSION_UNKNOWN` and quarantine the assigned agent into `AGENT_OCCUPANCY_UNKNOWN`. We do not blindly retry or blindly mark the call failed. The `RecoveryService` periodically polls the carrier API to determine whether the call leg was actually dialed. If the carrier confirms the call was dialed, we reconcile it with the quarantined agent. If the carrier confirms the call was never placed, we transition the call to `CANCELLED` and return the agent to `AVAILABLE`."
- **Key Files:** `src/smartdialer/domain/enums.py` (`CallStatus.SUBMISSION_UNKNOWN`, `AgentStatus.AGENT_OCCUPANCY_UNKNOWN`), `src/smartdialer/infrastructure/recovery/recovery_service.py`.

---

### Question 16: What is the difference between SQLite and PostgreSQL concurrency behavior?

- **Concise Answer:** "In SQLite with WAL mode, readers do not block writers and writers do not block readers, but only one write transaction can execute at a time. Concurrency across workers is achieved through short transactions, busy timeouts (30s), and atomic conditional Compare-And-Swap (CAS) updates on row versions. In PostgreSQL, true multi-worker concurrency is supported via row-level locks and `SELECT ... FOR UPDATE SKIP LOCKED`. Multiple workers can reserve disjoint sets of agents and leads simultaneously with zero lock contention or serialization bottlenecks."
- **Key Files:** `tests/conftest.py` (WAL setup), `tests/integration/test_postgresql_allocation_concurrency.py`.

---

### Question 17: Why are supervisory agents read-only?

- **Concise Answer:** "In safety-critical telephony, operational control paths must be 100% deterministic, auditable, and mathematically bounded. Autonomous AI agents modifying database records or adjusting dialing rates in real time introduce unpredictable feedback loops and non-deterministic failure modes. Our supervisory agents receive an immutable `TelemetrySnapshot` and act as read-only diagnostic observers. They analyze metric drift, explain anomalies, and publish alerts to human operators without write permissions to the operational database or dialer engine."
- **Key Files:** `src/smartdialer/application/supervision/base.py`, `src/smartdialer/application/supervision/orchestrator.py`.

---

### Question 18: What would you improve if given another two weeks?

- **Concise Answer:** "Given another two weeks, I would focus on three specific production enhancements:
1. **Live Telecom Carrier Integration:** Implement live SIP/REST adapters for Twilio and Plivo using their official SDKs alongside our existing mock providers.
2. **Distributed Redis Agent Indexing:** Offload agent heartbeat tracking and available agent discovery from PostgreSQL table queries to Redis sorted sets, scaling agent allocation throughput to 50,000+ agents.
3. **Kafka/RabbitMQ Outbox Streaming:** Replace database outbox polling with Change Data Capture (Debezium) streaming outbox events directly to a Kafka topic for sub-millisecond dispatch latency."
