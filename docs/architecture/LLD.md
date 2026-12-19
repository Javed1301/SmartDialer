# Low-Level Design (LLD)
## SmartDialer — Component Specifications, Interfaces & Implementation Details

**Document Version:** 2.2.0 (FINAL CONTRACT CLARIFIED & TRACEABILITY AUDITED)  
**Date:** 2026-11-24  

---

## 1. Domain Layer Specifications

### 1.1 Enums & Types
```python
from enum import Enum

class AgentStatus(str, Enum):
    OFFLINE = "OFFLINE"
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    DIALING = "DIALING"
    BRIDGING = "BRIDGING"                               # Atomic claim in-progress; bridge authorized
    CONNECTED = "CONNECTED"
    WRAP_UP = "WRAP_UP"
    PAUSED = "PAUSED"
    AGENT_OCCUPANCY_UNKNOWN = "AGENT_OCCUPANCY_UNKNOWN" # Quarantined: bound call outcome unresolved

class CallStatus(str, Enum):
    QUEUED = "QUEUED"
    RESERVED = "RESERVED"
    INITIATED = "INITIATED"
    SUBMISSION_UNKNOWN = "SUBMISSION_UNKNOWN"             # Timeout during provider submission
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"   # Background reconciliation in progress
    RECONCILIATION_ESCALATED = "RECONCILIATION_ESCALATED" # Operational quarantine: provider outcome unresolved
    RINGING = "RINGING"
    ANSWERED = "ANSWERED"                                 # Borrower handset picked up; pre-bridge validated
    BRIDGING = "BRIDGING"                                 # Bridge authorized & claimed in DB; provider bridge executing
    CONNECTED = "CONNECTED"                               # Provider confirmed audio bridge complete
    COMPLETED = "COMPLETED"                               # Terminal (Normal Hangup)
    FAILED = "FAILED"                                     # Terminal (Confirmed Failure/Absence)
    CANCELLED = "CANCELLED"                               # Terminal (Safety Abandon/Worker Crash Pre-Dispatch)

class DialingMode(str, Enum):
    PROGRESSIVE = "PROGRESSIVE"
    PREDICTIVE = "PREDICTIVE"

class SafetyDecisionType(str, Enum):
    APPROVE = "APPROVE"
    REDUCE = "REDUCE"
    REJECT = "REJECT"
    PROGRESSIVE_FALLBACK = "PROGRESSIVE_FALLBACK"
```

### 1.2 Agent State Machine (`AgentStateMachine`) — Strict Occupancy Quarantine
- **Responsibility:** Enforce legal transitions across agent lifecycle.
- **Valid Transition Graph:**
  - `OFFLINE` $\to$ `AVAILABLE`
  - `AVAILABLE` $\to$ `RESERVED`, `PAUSED`, `OFFLINE`
  - `RESERVED` $\to$ `DIALING`, `AVAILABLE` (if call rejected pre-dispatch), `AGENT_OCCUPANCY_UNKNOWN` (submission unknown), `OFFLINE`
  - `DIALING` $\to$ `BRIDGING`, `AVAILABLE` (call failed/unanswered), `AGENT_OCCUPANCY_UNKNOWN` (connection dropped), `OFFLINE`
  - `BRIDGING` $\to$ `CONNECTED` (provider bridge confirmed), `OFFLINE` (bridge failed/agent disconnected), `DIALING` (bridge rollback)
  - `AGENT_OCCUPANCY_UNKNOWN` $\to$ `BRIDGING` (late answer verified across all 5 checks), `AVAILABLE` (authoritative provider termination confirmed), `OFFLINE` (operator manual release)
  - `CONNECTED` $\to$ `WRAP_UP`, `OFFLINE`
  - `WRAP_UP` $\to$ `AVAILABLE`, `PAUSED`, `OFFLINE`
  - `PAUSED` $\to$ `AVAILABLE`, `OFFLINE`

### 1.3 Call State Machine (`CallStateMachine`) — ANSWERED vs BRIDGING Transition Mechanics
SmartDialer formally distinguishes the arrival of an `ANSWERED` event from the execution of the `BRIDGING` claim:

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RESERVED : Allocator Pair (Stable Idempotency Key Written)
    QUEUED --> CANCELLED : Campaign Paused / Lead Purged

    RESERVED --> INITIATED : Confirmed Provider 200/202
    RESERVED --> SUBMISSION_UNKNOWN : Timeout on place_call()
    RESERVED --> FAILED : Confirmed Provider 4xx/5xx Reject
    RESERVED --> CANCELLED : Worker Crash Pre-Dispatch Sweep

    SUBMISSION_UNKNOWN --> RECONCILIATION_REQUIRED : 60s Lease Expiry
    SUBMISSION_UNKNOWN --> RINGING : Late Ringing Webhook Arrives
    SUBMISSION_UNKNOWN --> ANSWERED : Late Answer Webhook Arrives
    SUBMISSION_UNKNOWN --> COMPLETED : Late Completed Webhook Arrives
    SUBMISSION_UNKNOWN --> FAILED : Authoritative Provider Status: "Never Placed / Confirmed Absence"

    RECONCILIATION_REQUIRED --> RINGING : Provider Confirms: "Ringing"
    RECONCILIATION_REQUIRED --> ANSWERED : Provider Confirms: "Answered"
    RECONCILIATION_REQUIRED --> COMPLETED : Provider Confirms: "Completed"
    RECONCILIATION_REQUIRED --> FAILED : Provider Confirms: "Absence Confirmed" (Safe Free)
    RECONCILIATION_REQUIRED --> RECONCILIATION_ESCALATED : 3x Recon Attempts Timed Out / Inconclusive

    INITIATED --> RINGING : 180 Ringing Webhook
    INITIATED --> ANSWERED : 200 OK Early Answer Webhook
    INITIATED --> COMPLETED : Immediate Borrower Hangup
    INITIATED --> FAILED : Busy / Network Congestion
    INITIATED --> CANCELLED : In-Flight Timeout Sweep

    RINGING --> ANSWERED : Borrower Picked Up
    RINGING --> COMPLETED : Quick Borrower Hangup
    RINGING --> FAILED : No Answer / Unreachable

    ANSWERED --> BRIDGING : 5-Point Validation Passed; Atomic DB CAS Claimed
    ANSWERED --> CANCELLED : ZERO-ORPHAN RULE - Agent Disconnected / Ineligible!
    ANSWERED --> FAILED : Media Bridge Failure

    BRIDGING --> CONNECTED : Provider Confirms: "Bridge Audio Established"
    BRIDGING --> CANCELLED : Provider Bridge Failed / Worker Crash Post-Claim Sweep

    CONNECTED --> COMPLETED : Normal Call Hangup
    CONNECTED --> FAILED : Network Drop Mid-Call

    COMPLETED --> [*] : Terminal
    FAILED --> [*] : Terminal
    CANCELLED --> [*] : Terminal
```

- **Permitted Transition Sequence for ANSWERED Webhook:**
  - An incoming webhook `event_type = 'ANSWERED'` is legal when current call status is in:
    `{RINGING, INITIATED, SUBMISSION_UNKNOWN, RECONCILIATION_REQUIRED, ANSWERED}`.
  - If current status is `RINGING` / `INITIATED` / `SUBMISSION_UNKNOWN`: The atomic CAS transitions the call to `BRIDGING` directly (with `ANSWERED` recorded as the triggering event in audit log).
  - If current status is already `ANSWERED` (e.g. from an early webhook): The CAS transitions from `ANSWERED` $\to$ `BRIDGING`.
  - If current status is already `BRIDGING`, `CONNECTED`, or any terminal state (`COMPLETED`, `FAILED`, `CANCELLED`): The CAS returns 0 rows. The duplicate webhook is cleanly acknowledged without initiating a second bridge.

---

## 2. Application & Pacing Layer Specifications

### 2.1 Predictive Pacing Engine (`PredictivePacingEngine`)
- **Responsibility:** Pure mathematical formulation of desired dial volume based on EWMA turnover.
- **Primary vs. Supporting Mode Specification:**
  - **Progressive Mode** is the **primary baseline operational mode** ($1:1$ agent-bound dialing, deterministic zero-orphan safety).
  - **Predictive Mode** is implemented as an **advisory pacing overlay** on top of Progressive dialing. It computes recommended call batches using the EWMA model:
    $$\text{Expected Freed} = A_c \times \left( \frac{T_{\text{ring}}}{\bar{T}_{\text{talk}}} \right) \times 0.75$$
    $$\text{Net Capacity} = \max\left(0, \; A_a + \text{Expected Freed} - (C_r \times \hat{R}_{\text{ans}})\right)$$
    $$\text{Final Proposed} = \left\lfloor \frac{\text{Net Capacity}}{\hat{R}_{\text{ans}}} \times S_{\text{margin}} \times F_{\text{latency}} \times F_{\text{abandon}} \times C_{\text{sample}} \right\rfloor$$
  - The Predictive Engine **NEVER** initiates calls directly. It only produces an advisory proposal passed to the Safety Controller.

### 2.2 Independent Safety Controller (`SafetyController`) — 3-Zone Threshold & Unified 15-Second Recovery
- **Responsibility:** Mandatory, authoritative authorization gate between Pacing Engine and Call Allocator.
- **Unified 15-Second Sliding Window & 3-Tier Threshold with Hysteresis:**
  $$\text{Drop Rate} = \frac{\max_{t \in [T-15, T]} (\text{Available}(t)) - \text{Available}(T)}{\max_{t \in [T-15, T]} (\text{Available}(t))}$$
  1. **Zone 1: Normal Operating Band ($\text{Drop Rate} < 0.15$):**
     - Full operational authority. Pacing proposals are evaluated against campaign limits and capacity (`APPROVE` or `REDUCE`).
  2. **Zone 2: Intermediate Cautious Band ($0.15 \le \text{Drop Rate} < 0.30$):**
     - **Behavior:** The controller immediately engages **Progressive-Only Cautious Mode** (`PROGRESSIVE_FALLBACK`).
     - **Constraint:** Overdialing is prohibited; approved calls are strictly capped at $\min(\text{Proposed}, \; A_a)$.
     - **Hysteresis Gate:** Returning from Zone 2 to Zone 1 requires **15 continuous 1-second samples** where $\text{Drop Rate} < 0.15$ and provider circuit breaker is `CLOSED`.
  3. **Zone 3: Emergency Brake Band ($\text{Drop Rate} \ge 0.30$):**
     - **Behavior:** Triggers an immediate **`REJECT` (0 calls approved)**. Outbound dialing halts instantaneously.
  4. **Universal 15-Second Warm-up & Recovery Invariant:**
     - Applies identically to: **Cold Campaign Startup**, **Controller Process Restart**, **Missing Observations**, **Recovery from Zone 3**, and **Post-Outage Reset**. Predictive overdialing is strictly locked in Cautious Mode ($1:1$) until **15 continuous healthy samples** are collected.

### 2.3 Transactional Call Allocator (`CallAllocator`) — Idempotency Key & Borrower Selection
- **Stable Idempotency Key Generation:**
  `idempotency_key = f"call_{campaign_id}_{borrower_id}_{attempt_count + 1}_{uuid.uuid4().hex[:12]}"`
  Persisted in `calls.idempotency_key` with a unique index. Worker restarts and retries reuse this exact key.
- **Deterministic Borrower Selection Query:**
  ```sql
  SELECT * FROM borrowers 
  WHERE campaign_id = :campaign_id 
    AND status = 'PENDING' 
    AND (cooldown_until IS NULL OR cooldown_until < CURRENT_TIMESTAMP)
    AND attempt_count < :max_attempts
  ORDER BY 
    attempt_count ASC, 
    last_attempt_at ASC NULLS FIRST, 
    id ASC
  LIMIT :approved_count;
  ```

---

## 3. Infrastructure & Provider Layer Specifications

### 3.1 Provider Submission Uncertainty & Authoritative Absence Semantics
1. **Submission Attempt:** Outbox dispatcher reads `OutboxEvent` and calls `provider.place_call(idempotency_key=persisted_key)`.
   - Dispatch timestamp written to `calls.dispatched_at`. The 60-second quench window begins at `dispatched_at`, NOT `created_at`.
2. **Three-Way Outcome Handling:**
   - **Confirmed Acceptance (HTTP 200/202):** Call transitions to `INITIATED`.
   - **Confirmed Rejection (HTTP 4xx/5xx):** Call transitions to `FAILED`. Agent released to `AVAILABLE`. Borrower returned to `PENDING` with cooldown.
   - **Unknown Outcome (HTTP Timeout / Network Drop):** Call transitions to `SUBMISSION_UNKNOWN`. Assigned agent transitions to `AGENT_OCCUPANCY_UNKNOWN`. Borrower lead transitions to `UNDER_RECONCILIATION`.
3. **Provider Lookup Consistency & Authoritative Absence:**
   - Queries returning 404 within 60s of `dispatched_at` are treated as `RECORD_PENDING`. Quarantines remain held.
   - A 404 is classified as **Authoritative Confirmed Absence** ONLY IF $\ge 60$s have elapsed since `dispatched_at` AND two consecutive queries separated by 15s return explicit 404.
4. **Authoritative Carrier Cancellation Semantics:**
   - An HTTP 200/202 from the carrier indicates **cancellation request accepted**, NOT call termination confirmed.
   - The assigned agent is **NOT** released to `AVAILABLE` upon HTTP 200 acceptance. The agent remains held until the carrier delivers a confirmed termination webhook (`COMPLETED` / `FAILED` / `CANCELLED`) or authoritative status reconciliation confirms the call is dead.

### 3.2 Telecom Provider Interface (`ITelecomProvider`)
```python
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Dict, Any
from enum import Enum

class ProviderLookupResult(str, Enum):
    ACTIVE_CALL = "ACTIVE_CALL"               # Call confirmed ringing/answered
    TERMINATED_CALL = "TERMINATED_CALL"       # Call confirmed ended
    CONFIRMED_ABSENCE = "CONFIRMED_ABSENCE"   # Carrier confirms call was never placed (post-quench)
    TEMPORARILY_UNAVAILABLE = "TEMPORARILY_UNAVAILABLE" # Lookup API timed out / 503
    RECORD_PENDING = "RECORD_PENDING"         # Within 60s quench window

@dataclass(frozen=True)
class OutboundCallRequest:
    call_id: int
    campaign_id: int
    borrower_phone: str
    caller_id: str
    idempotency_key: str
    callback_url: str

@dataclass(frozen=True)
class OutboundCallResponse:
    provider_call_id: Optional[str]
    outcome: str # 'ACCEPTED', 'REJECTED', 'UNKNOWN'
    error_code: Optional[str] = None
    latency_ms: int = 0

class ITelecomProvider(ABC):
    @abstractmethod
    def get_provider_id(self) -> str: pass

    @abstractmethod
    async def place_call(self, request: OutboundCallRequest) -> OutboundCallResponse: pass

    @abstractmethod
    async def cancel_call(self, provider_call_id: str) -> bool: pass

    @abstractmethod
    async def bridge_call(self, provider_call_id: str, agent_id: int, bridge_idempotency_key: str) -> bool: pass

    @abstractmethod
    async def query_call_status(self, idempotency_key: str, elapsed_seconds: float) -> ProviderLookupResult: pass

    @abstractmethod
    def get_health_metrics(self) -> Dict[str, Any]: pass
```

### 3.3 Provider Event Processor (`ProviderEventProcessor`) — Atomic Call + Agent Claim
When an `ANSWERED` webhook arrives, concurrent workers are prevented from double-authorizing, colliding, or assigning the same agent to different calls via an **Atomic Call + Agent Claim executed within a Single Database Transaction**:

```python
async def handle_answered_event(self, call_id: int, event_id: str):
    # Step 1: Idempotency Check on Webhook Event ID
    async with get_db_session() as session:
        existing_event = await session.execute(
            select(ProviderEvent).where(ProviderEvent.provider_event_id == event_id)
        )
        if existing_event.scalar_one_or_none():
            return {"status": "DUPLICATE", "action": "ACK"}

        session.add(ProviderEvent(provider_event_id=event_id, call_id=call_id, event_type="ANSWERED"))
        await session.commit()

    # Step 2: Atomic Call + Agent Claim in a SINGLE Database Transaction (< 5ms)
    async with get_db_session() as session:
        # Atomic CAS 1: Call must be in an answerable state (including already recorded ANSWERED)
        call_stmt = (
            update(CallRecord)
            .where(
                CallRecord.id == call_id,
                CallRecord.status.in_([CallStatus.RINGING, CallStatus.INITIATED, CallStatus.SUBMISSION_UNKNOWN, CallStatus.ANSWERED]),
                CallRecord.agent_id.is_not(None)
            )
            .values(
                status=CallStatus.BRIDGING,
                bridge_idempotency_key=func.coalesce(
                    CallRecord.bridge_idempotency_key,
                    func.printf('bridge_%d_%d_%s', CallRecord.campaign_id, CallRecord.id, func.substr(func.hex(func.randomblob(8)), 1, 8))
                ),
                bridge_lease_expires_at=func.datetime('now', '+15 seconds'),
                version=CallRecord.version + 1
            )
            .returning(CallRecord.agent_id, CallRecord.provider_call_id, CallRecord.bridge_idempotency_key)
        )
        call_result = await session.execute(call_stmt)
        call_row = call_result.fetchone()

        if not call_row:
            # Another worker already claimed the bridge, or call is in terminal/invalid state
            return {"status": "ALREADY_CLAIMED_OR_TERMINAL", "action": "ACK"}

        agent_id, provider_call_id, bridge_key = call_row

        # Atomic CAS 2: Inside the SAME transaction, claim the Agent row.
        # CRITICAL: Validates that Agent's current_call_id strictly equals THIS call_id
        # and that the Agent is in a legal waiting state with active heartbeat.
        agent_stmt = (
            update(Agent)
            .where(
                Agent.id == agent_id,
                Agent.status.in_([AgentStatus.DIALING, AgentStatus.AGENT_OCCUPANCY_UNKNOWN]),
                Agent.current_call_id == call_id,  # Guarantees no other call can claim this agent
                Agent.last_heartbeat_at >= func.datetime('now', '-45 seconds')
            )
            .values(
                status=AgentStatus.BRIDGING,
                bridge_lease_expires_at=func.datetime('now', '+15 seconds'),
                version=Agent.version + 1
            )
            .returning(Agent.id)
        )
        agent_result = await session.execute(agent_stmt)
        agent_row = agent_result.fetchone()

        if not agent_row:
            # FAILED AGENT CAS: Agent disconnected, heartbeat stale, or hijacked by competing worker.
            # Invariant: A failed Agent CAS immediately rolls back the Call CAS!
            await session.rollback()

            # Execute Zero-Orphan cancellation in a fresh transaction
            async with get_db_session() as cancel_session:
                await cancel_session.execute(
                    update(CallRecord)
                    .where(CallRecord.id == call_id)
                    .values(status=CallStatus.CANCELLED, failure_reason="SAFETY_ABANDONED_AGENT_UNAVAILABLE_AT_BRIDGE")
                )
                await cancel_session.commit()

            # Non-blocking async carrier cancellation post-commit
            await self.provider.cancel_call(provider_call_id)
            return {"status": "SAFETY_ABANDONED", "action": "TERMINATED"}

        # BOTH CAS updates succeeded inside the SAME transaction! Commit atomically.
        await session.commit()

    # Step 3: Post-Commit Non-Blocking Provider Bridge Dispatch
    bridge_ok = await self.provider.bridge_call(provider_call_id, agent_id, bridge_key)

    # Step 4: Final Confirmation Update
    async with get_db_session() as session:
        if bridge_ok:
            await session.execute(update(CallRecord).where(CallRecord.id == call_id).values(status=CallStatus.CONNECTED))
            await session.execute(update(Agent).where(Agent.id == agent_id).values(status=AgentStatus.CONNECTED))
        else:
            await session.execute(update(CallRecord).where(CallRecord.id == call_id).values(status=CallStatus.FAILED, failure_reason="PROVIDER_BRIDGE_FAILED"))
            await session.execute(update(Agent).where(Agent.id == agent_id).values(status=AgentStatus.AVAILABLE, current_call_id=None))
        await session.commit()

    return {"status": "CONNECTED" if bridge_ok else "BRIDGE_FAILED", "action": "COMPLETE"}
```

---

## 4. Database Portability & One-Active-Call-Per-Agent Constraint

### 4.1 Strict Database Constraints (SQLite and PostgreSQL)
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

- **Behavior:**
  - If a worker attempts to insert or update an agent into a second active call, the database engine throws an `IntegrityError` immediately, aborting the transaction.
  - As soon as a call enters terminal status (`COMPLETED`, `FAILED`, `CANCELLED`), it drops out of the partial index, cleanly allowing the agent to take subsequent calls.
  - Works identically on SQLite and PostgreSQL.

### 4.2 SQLite Local Engine Configuration
```python
engine = create_async_engine(
    "sqlite+aiosqlite:///./smartdialer.db",
    connect_args={"timeout": 30.0},
    poolclass=NullPool
)

@event.listens_for(engine.sync_engine, "connect")
def setup_sqlite_pragmas(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA busy_timeout=30000;")
    cursor.close()
```
