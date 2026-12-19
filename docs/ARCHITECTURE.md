# SmartDialer Architecture Specification

> **Comprehensive Architectural Design, Component Boundaries, Concurrency Guarantees, and Dataflow Analysis**

---

## 1. High-Level Architecture

SmartDialer is engineered around a strict unidirectional control pipeline with non-bypassable safety gating, decoupled asynchronous telecom carrier I/O, and an out-of-band supervisory layer.

### System Architecture Diagram

```mermaid
flowchart TD
    subgraph ClientLayer["API & Ingress Layer"]
        API["Dialer API\n(FastAPI /api/dialer/run)"]
        WebhookAPI["Webhook Ingestion API\n(FastAPI /api/providers/{name}/events)"]
        SupervisionAPI["Supervisory Telemetry API\n(FastAPI /api/supervision)"]
    end

    subgraph DecisionLayer["Decision & Authorization Pipeline"]
        PacingEngine["Predictive Pacing Engine\n(Advisory / Statistical)"]
        SafetyController["Safety Controller\n(Non-Bypassable Authorization Gate)"]
    end

    subgraph ExecutionLayer["State-Changing Operational Layer"]
        CallAllocator["Call Allocator\n(Atomic CAS / Row Locks / Leases)"]
        OutboxTable[("Transactional Outbox\n(outbox_events Table)")]
        OutboxDispatcher["Outbox Dispatcher Daemon\n(SKIP LOCKED / Retry Worker)"]
    end

    subgraph StorageLayer["Authoritative Relational Storage"]
        DB[("PostgreSQL 16 / SQLite WAL\nAgents, Borrowers, Calls\nidx_calls_active_agent")]
    end

    subgraph TelecomLayer["Telecom Carrier Abstraction"]
        ProviderAdapter["Telecom Provider Interface\n(BaseTelecomProvider)"]
        Carriers["Telecom Carriers\n(MockProviderA / MockProviderB / Live)"]
    end

    subgraph EventAndRecovery["Event Processing & Recovery"]
        EventProcessor["Provider Event Processor\n(Monotonic Ordinal FSM)"]
        RecoveryService["Background Recovery Daemon\n(Lease Expiry / Quench Sweep)"]
    end

    subgraph SupervisoryLayer["Bounded Supervisory Layer (Read-Only)"]
        TelemetryService["ReadOnlyTelemetryService\n(Transactional Read Replica / Snapshot)"]
        Orchestrator["Supervisory Orchestrator\n(Concurrent Assessment)"]
        Agents["5 Supervisory Observers\n(Campaign, Pacing, Provider, Recon, Safety)"]
        AlertSink["Anomaly Alert Sink\n(Alert Persistence & Idempotency)"]
    end

    %% Pipeline Flow
    API -->|1. Run Cycle| PacingEngine
    PacingEngine -->|2. Proposal (Count & Reasoning)| SafetyController
    SafetyController -->|3. Authorized Quota (Approve/Reduce/Reject)| CallAllocator
    CallAllocator -->|4. Atomic CAS Reservation| DB
    CallAllocator -->|5. Insert Call & Outbox Event| OutboxTable

    %% Outbox Dispatch
    OutboxTable -.->|6. Fetch Pending (FOR UPDATE SKIP LOCKED)| OutboxDispatcher
    OutboxDispatcher -->|7. Invoke Provider (Outside DB Tx)| ProviderAdapter
    ProviderAdapter -->|8. Initiate Call HTTP Call| Carriers

    %% Webhook Ingestion
    Carriers -.->|9. Asynchronous Webhook| WebhookAPI
    WebhookAPI -->|10. Verify HMAC & Monotonic Process| EventProcessor
    EventProcessor -->|11. Monotonic FSM State Update| DB

    %% Recovery
    RecoveryService -.->|Periodic Sweep Stale Leases & Ambiguities| DB

    %% Supervisory Telemetry (Read-Only)
    DB -.->|Read-Only Queries| TelemetryService
    TelemetryService --> Orchestrator
    Orchestrator --> Agents
    Agents --> AlertSink
    AlertSink -.-> SupervisionAPI
```

---

## 2. Component Responsibilities & Boundary Classification

To guarantee strict correctness in a distributed environment, components in SmartDialer are segregated into three distinct architectural classes:
1. **Decision-Making Components (Advisory):** Compute recommendations or proposals. They have **zero** direct authority to change database state or initiate telephony actions.
2. **Authoritative Authorization Components (Gating):** Validate proposals against hard mathematical invariants and system health constraints.
3. **State-Changing Operational Components (Execution):** Execute atomic database mutations and external network dispatches.

| Component | Architecture Class | Allowed State Mutations | Can Dispatch Telecom I/O? | Primary Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **Predictive Pacing Engine** | Decision-Making (Advisory) | **None** | **No** | Computes statistical call proposal count based on EWMA answer rates, queue depths, and remaining talk time. |
| **Safety Controller** | Authoritative Authorization | **None** | **No** | Evaluates pacing proposals against real-time database state; clamps or rejects proposals. |
| **Call Allocator** | State-Changing Operational | Agents, Borrowers, Calls, Outbox | **No** (Database only) | Performs atomic conditional reservation (CAS) of eligible agents and leads; writes transactional outbox records. |
| **Outbox Dispatcher** | State-Changing Operational | Outbox Status, Call Submissions | **Yes** (Via Provider Adapter) | Polls outbox table, acquires row locks (`SKIP LOCKED`), and dispatches calls to providers outside transactions. |
| **Telecom Providers** | External Infrastructure | **None** | **Yes** (Carrier APIs) | Translates internal dialer requests into carrier telephony sessions; emits asynchronous webhook events. |
| **Provider Event Processor** | State-Changing Operational | Calls, Agents, Borrowers | **No** | Ingests carrier webhooks; validates monotonic ordinal rank; advances FSMs. |
| **Recovery Service** | State-Changing Operational | Calls, Agents, Borrowers | **No** (Cancels/Reconciles) | Sweeps expired reservation leases, quenches unknown provider submissions, and flags escalations. |
| **Supervisory Agents** | Observational (Read-Only) | **None** (Only writes to Alert Sink) | **No** | Read-only telemetry inspection; detects systemic anomalies, metric drift, and invariant violations. |

---

## 3. Progressive Dialing Flow

Progressive dialing operates under a strict 1:1 invariant:
$$M_{\text{outbound}} \le N_{\text{available\_agents}}$$

### Progressive Step-by-Step Execution:
1. **Trigger:** The dialer run cycle is invoked via `POST /api/dialer/run` with `dialing_mode = PROGRESSIVE`.
2. **Capacity Assessment:** The Pacing Engine queries the live count of agents with status `AVAILABLE` whose heartbeat was received within the last 45 seconds ($N_{\text{avail}}$).
3. **1:1 Proposal:** The engine proposes exactly $M = \min(N_{\text{avail}}, \text{LeadQueueCount}, \text{CampaignMaxConcurrentCalls})$.
4. **Safety Authorization:** The Safety Controller verifies that $M \le N_{\text{avail}}$. Because progressive mode never overdials, the controller authorizes $M$ directly.
5. **Atomic Allocation:** The `CallAllocator` selects $M$ available agents and $M$ pending borrower leads. For each pair, an atomic Compare-And-Swap (CAS) update transitions the agent from `AVAILABLE` to `RESERVED` with a 30-second lease, and creates a `CallRecord` in state `RESERVED`.
6. **Transactional Outbox Record:** In the same database transaction, an `outbox_events` record is written with payload containing the call parameters and a deterministic idempotency key.
7. **Dispatch:** The transaction commits. The `OutboxDispatcher` picks up the outbox event and invokes the telecom provider. The call transitions to `INITIATED` upon HTTP 200/202 acceptance.

---

## 4. Predictive Dialing Flow

Predictive dialing dispatches calls ahead of agent availability to absorb dialing latency and unanswered attempts.

### Predictive Step-by-Step Execution:
1. **Trigger:** Dialer cycle runs with `dialing_mode = PREDICTIVE`.
2. **Statistical Rate Estimation:**
   - The Pacing Engine retrieves the Exponentially Weighted Moving Average (EWMA) answer rate ($\hat{P}_{\text{ans}}$, default $\alpha = 0.1$).
   - Calculates currently active agents ($N_{\text{active}}$), agents currently in wrap-up or nearing call completion ($N_{\text{finishing}}$), and in-flight ringing calls ($N_{\text{ringing}}$).
   - Proposes a target batch size:
     $$M_{\text{proposed}} = \left\lfloor \frac{N_{\text{available}} + N_{\text{finishing}}}{\max(\hat{P}_{\text{ans}}, 0.10)} \right\rfloor - N_{\text{ringing}}$$
3. **Safety Controller Interception:**
   - The proposal $M_{\text{proposed}}$ is submitted to the `SafetyController`.
   - The Pacing Engine cannot proceed without explicit authorization.
4. **Safety Verification Checks:**
   - **Hard Overdial Ceiling:** Verifies that total calls in flight plus authorized calls do not exceed the campaign overdial clamp:
     $$N_{\text{in\_flight}} + M_{\text{auth}} \le \lfloor N_{\text{eligible\_agents}} \times \text{MAX\_OVERDIAL\_RATIO} \rfloor$$
   - **Abandonment Rate Enforcement:** If the rolling 30-minute abandonment rate exceeds 3.0% (`MAX_PERMITTED_ABANDON_RATE`), the proposal is rejected or clamped to 0.
   - **Circuit Breaker Check:** If the telecom provider circuit breaker is `OPEN` or error rate $> 25\%$, the controller forces `PROGRESSIVE_FALLBACK`.
   - **Sudden Agent Departure Check:** If agent drop rate $> 30\%$ in the last 60 seconds, the controller rejects the proposal and forces progressive fallback.
5. **Allocation & Outbox Generation:** Once clamped to $M_{\text{auth}}$, the `CallAllocator` reserves eligible leads and writes outbox dispatch records.

---

## 5. Safety Controller Authorization Boundary

### Why the Pacing Engine Cannot Bypass Safety
In naive dialer designs, predictive algorithms directly call provider dispatch APIs. If the pacing math encounters a divide-by-zero, uncalibrated probability, or stale cache, the system can dial hundreds of excess calls, causing catastrophic regulatory abandonment violations.

SmartDialer enforces a non-bypassable architectural barrier:
1. **Type Separation:** The Pacing Engine outputs an immutable `PacingProposal` value object. It does not accept database session references or provider clients.
2. **Gated Dependency Injection:** The `CallAllocator` interface strictly requires a signed/validated `SafetyAuthorization` object. Any invocation lacking this authorization raises an unhandled `UnauthorizedDialingAttemptError`.
3. **Encapsulated Dispatch:** Only the `OutboxDispatcher` can initiate network calls to telecom providers. The dispatcher only processes records that were written to the `outbox_events` table by an authorized allocation run.
4. **Authoritative Grounding:** The Safety Controller queries the database directly to verify real-time state; it never trusts cached or caller-provided agent counts.

---

## 6. Atomic Allocation & Database Concurrency

When multiple dialer worker processes run concurrently against the same campaign, competing workers must not reserve the same agent or borrower.

### PostgreSQL 16 Implementation (`SKIP LOCKED`)
In PostgreSQL, allocation utilizes row-level locking with `SKIP LOCKED`:
```sql
-- Atomically select and lock available agents with fresh heartbeats
SELECT id FROM agents
WHERE campaign_id = :campaign_id
  AND status = 'AVAILABLE'
  AND last_heartbeat_at > :heartbeat_cutoff
ORDER BY id ASC
LIMIT :quota
FOR UPDATE SKIP LOCKED;

-- Atomically select and lock pending borrower leads
SELECT id FROM borrowers
WHERE campaign_id = :campaign_id
  AND status = 'PENDING'
  AND attempts_count < :max_attempts
ORDER BY priority DESC, id ASC
LIMIT :quota
FOR UPDATE SKIP LOCKED;
```
`SKIP LOCKED` allows concurrent workers to lock disjoint sets of rows simultaneously without blocking, serializing, or encountering deadlocks.

### SQLite WAL Mode Implementation (Atomic CAS)
In SQLite, where row-level locks do not exist, allocation uses atomic Compare-And-Swap (CAS) conditional UPDATE statements:
```sql
UPDATE agents
SET status = 'RESERVED',
    reservation_lease_expires_at = :lease_expiry,
    version = version + 1
WHERE id = :agent_id
  AND status = 'AVAILABLE';
```
The application checks `cursor.rowcount`. If `rowcount == 0`, another worker claimed the agent, and the allocator safely aborts that specific reservation without failing the entire cycle.

### Physical Constraint Invariant: `idx_calls_active_agent`
To physically guarantee that no agent can be linked to more than one active call at any time, a database partial unique index is enforced:
```sql
CREATE UNIQUE INDEX idx_calls_active_agent
ON calls (agent_id)
WHERE agent_id IS NOT NULL
  AND status IN (
      'RESERVED', 'INITIATED', 'SUBMISSION_UNKNOWN',
      'CANCEL_REQUESTED', 'RECONCILIATION_REQUIRED',
      'RECONCILIATION_ESCALATED', 'RINGING', 'ANSWERED',
      'BRIDGING', 'CONNECTED'
  );
```
Even if application logic contained a concurrency race, the relational database engine rejects any second active call referencing the same agent with an `IntegrityError` (`UniqueViolationError`).

---

## 7. Transactional Outbox & Provider Dispatch

Holding database transaction locks open across remote network I/O is an anti-pattern that leads to connection pool exhaustion, elevated database latency, and deadlock cascades.

### Outbox Decoupling Flow:
1. **Inside Transaction:**
   - Reserve agent and borrower lead.
   - Insert `CallRecord` in state `RESERVED`.
   - Insert record into `outbox_events` table (`status='PENDING'`).
   - Commit transaction. Database locks are held for $< 5$ milliseconds.
2. **Outside Transaction (Outbox Dispatcher):**
   - The `OutboxDispatcher` background worker scans for `PENDING` outbox records.
   - In PostgreSQL, claims batch with `SELECT ... FOR UPDATE SKIP LOCKED` and sets `status='PROCESSING'`.
   - Dispatches HTTP call to telecom carrier provider adapter outside of any database transaction.
   - If provider responds with HTTP 200/202 (Session Accepted):
     - Opens a short database transaction.
     - Updates `CallRecord` to `INITIATED` and sets `provider_call_id`.
     - Updates `outbox_events` to `PUBLISHED`.
   - If provider times out or network fails:
     - Outbox status is set to `FAILED`.
     - Call enters `SUBMISSION_UNKNOWN` and triggers the recovery pipeline.

---

## 8. Provider Webhook Ingestion & Monotonic FSM

Telecom providers send asynchronous HTTP POST webhooks communicating call lifecycle changes (`RINGING`, `ANSWERED`, `COMPLETED`, `FAILED`).

### Ingestion Pipeline:
1. **Authentication:** The `WebhookAPI` extracts the `X-Provider-Signature` header and computes HMAC SHA-256 over the raw request payload using the provider's shared secret. Requests with invalid signatures are rejected immediately with HTTP 401.
2. **Idempotent Ingestion Table:** The raw event is stored in the `provider_events` table with a composite unique index on `(provider_name, event_id)`. If the carrier delivers the identical webhook twice, the database unique constraint rejects the duplicate, returning HTTP 200 without executing duplicate business logic.
3. **Monotonic Ordinal Rank Protection:**
   The `CallStateMachine` assigns every call state an ordinal rank:
   ```
   QUEUED(0) -> RESERVED(1) -> INITIATED(2) -> RINGING(3) -> ANSWERED(4) -> BRIDGING(5) -> CONNECTED(6) -> COMPLETED(7)
   ```
   If a carrier webhook arrives out of sequence (e.g., `RINGING` arrives after `ANSWERED` or `COMPLETED`), the state machine verifies:
   $$\text{Rank}(S_{\text{event}}) \le \text{Rank}(S_{\text{current}})$$
   Out-of-order stale events are safely ignored and logged without regressing call progress.
4. **Terminal State Immutability:** Once a call reaches absorbing terminal states (`COMPLETED`, `FAILED`, `CANCELLED`), no subsequent event can resurrect the call.

---

## 9. 5-Point Handset Bridge Validation

When a borrower handset picks up, the provider sends an `ANSWERED` webhook. Connecting audio to an invalid, disconnected, or already-busy agent creates an abandoned call compliance violation.

Before authorizing the audio bridge (`CallStatus.BRIDGING`), the `ProviderEventProcessor` validates 5 invariants:
1. **Agent Still Assigned:** `call.agent_id` is not null and points to a valid agent entity.
2. **Agent State Valid:** Agent must be in status `RESERVED`, `DIALING`, or `AGENT_OCCUPANCY_UNKNOWN`.
3. **Fresh Heartbeat:** Agent's `last_heartbeat_at` must be within 45 seconds of current timestamp.
4. **Campaign Active:** The associated campaign must be `ACTIVE` (not `PAUSED` or `ARCHIVED`).
5. **No Conflicting Call:** The agent must have zero other calls in `BRIDGING` or `CONNECTED` status.

**Zero-Orphan Guarantee:** If any of the 5 checks fail (e.g., agent disconnected while phone was ringing), the dialer **immediately aborts the bridge**, issues a carrier cancellation request, and marks the call `CANCEL_REQUESTED`. The borrower is never connected to dead air.

---

## 10. Recovery and Reconciliation Architecture

Distributed systems inevitably experience node crashes, network partitions, and carrier timeouts. The `RecoveryService` daemon runs every 5 seconds to reconcile ambiguous states.

### Handled Failure Modes:
1. **Worker Crash During Allocation:** If a worker crashes after updating an agent to `RESERVED` but before committing the call record or outbox event, the agent's `reservation_lease_expires_at` (30 seconds) expires. The recovery daemon cleanses the expired lease and transitions the agent back to `AVAILABLE`.
2. **Provider Submission Timeout (`SUBMISSION_UNKNOWN`):** If the provider adapter experiences an HTTP timeout while dispatching a call, the system cannot know whether the telecom provider actually initiated the call.
   - The call transitions to `SUBMISSION_UNKNOWN`.
   - The agent is transitioned to `AGENT_OCCUPANCY_UNKNOWN` (quarantined). The agent **cannot take new calls**.
   - The recovery daemon initiates carrier status queries.
   - If the carrier confirms the call was never created, the call is marked `CANCELLED` and the agent is returned to `AVAILABLE`.
   - If the carrier confirms the call was dialed, the call transitions to `RINGING` or `ANSWERED`, matching the quarantined agent.
3. **Quenched Unknown Submissions:** If the carrier API remains unresponsive after multiple reconciliation attempts, the call is escalated to `RECONCILIATION_ESCALATED` for human supervisory intervention.

---

## 11. Supervisory Agent Architecture

SmartDialer implements a bounded multi-agent supervisory subsystem that monitors operations out-of-band:

```mermaid
flowchart LR
    Telemetry["ReadOnlyTelemetryService\n(DB Snapshot)"] --> Orchestrator["Supervisory Orchestrator"]
    Orchestrator --> Agent1["CampaignSupervisorAgent\n(Lead Exhaustion & Pacing)"]
    Orchestrator --> Agent2["PacingAnalystAgent\n(EWMA Drift & Model Fit)"]
    Orchestrator --> Agent3["ProviderHealthAgent\n(Latency, Errors, Circuits)"]
    Orchestrator --> Agent4["ReconciliationAgent\n(Quarantines & Escalations)"]
    Orchestrator --> Agent5["SafetyAuditAgent\n(Invariant Verification)"]
    Agent1 --> Sink["AlertSink\n(In-Memory & Persistent)"]
    Agent2 --> Sink
    Agent3 --> Sink
    Agent4 --> Sink
    Agent5 --> Sink
```

### Architectural Guarantees:
- **Strictly Read-Only:** Supervisory agents receive an immutable `TelemetrySnapshot`. They have no references to the database write session, pacing engine, safety controller, or telecom adapters.
- **Concurrent Assessment:** The `SupervisoryOrchestrator` fans out evaluations across all 5 agents concurrently using `asyncio.gather()`.
- **Explainable Anomaly Alerts:** Agents generate structured, human-readable explanations of why anomalies occurred (e.g., why pacing clamped or why a carrier circuit breaker opened) and publish deduplicated alerts to the `IAlertSink`.

---

## 12. Simulation Architecture

SmartDialer includes an in-memory discrete-event simulation engine (`smartdialer.simulation`) designed for deterministic benchmarking and adversarial fault injection:
- **Deterministic Virtual Clock:** Time advances discretely event-by-event rather than using wall-clock sleeps, enabling 1-hour campaigns to simulate in $< 2$ seconds.
- **Reproducible PRNG:** Seeded random number generation (`seed=42`) guarantees 100% bit-exact reproducibility across test runs.
- **Adversarial Fault Injection:** Supports simulated carrier latency spikes, intermittent HTTP timeouts, dropped webhooks, duplicate webhook delivery, and mid-campaign agent dropouts.
- **Safety Invariant Monitoring:** The simulation asserts all 6 safety invariants continuously after every discrete event, mathematically proving that neither progressive nor predictive mode ever produces an orphan connected call or double-reservation.
