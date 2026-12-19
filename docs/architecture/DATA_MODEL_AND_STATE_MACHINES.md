# Database Schema and State Machines Specification
## SmartDialer — Entity-Relationship Models, Constraints & Finite State Automata

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Database Schema & Entity Relationships

The schema is designed to operate seamlessly on **SQLite (local development)** and **PostgreSQL 16 (production)** using standard SQLAlchemy 2.0 declarative models.

```mermaid
erDiagram
    CAMPAIGN ||--o{ AGENT : "assigned to"
    CAMPAIGN ||--o{ BORROWER : "targets"
    CAMPAIGN ||--o{ CALL_RECORD : "generates"
    CAMPAIGN ||--o{ SAFETY_DECISION_RECORD : "audited by"
    CAMPAIGN ||--o{ PACING_DECISION_RECORD : "pacing history"
    AGENT ||--o{ CALL_RECORD : "handles"
    BORROWER ||--o{ CALL_RECORD : "receives"
    CALL_RECORD ||--o{ PROVIDER_EVENT : "logs"
    CALL_RECORD ||--o| OUTBOX_EVENT : "dispatched via"

    CAMPAIGN {
        int id PK
        string name
        string status
        string dialing_mode
        int max_concurrent_calls
        float target_abandonment_rate
        int max_attempts_per_borrower
        int cooldown_period_seconds
        int version
        timestamp created_at
    }

    AGENT {
        int id PK
        string name
        string status
        int campaign_id FK
        int current_call_id
        timestamp last_heartbeat_at
        timestamp reserved_until
        int version
    }

    BORROWER {
        int id PK
        string name
        string phone_number
        int campaign_id FK
        string status
        int attempt_count
        timestamp last_attempt_at
        timestamp cooldown_until
        timestamp reserved_until
        int version
    }

    CALL_RECORD {
        int id PK
        int campaign_id FK
        int borrower_id FK
        int agent_id FK
        string status
        string provider_name
        string provider_call_id
        string idempotency_key UK
        timestamp initiated_at
        timestamp answered_at
        timestamp completed_at
        string failure_reason
        int version
    }

    OUTBOX_EVENT {
        int id PK
        string aggregate_id
        string event_type
        text payload
        string status
        int retry_count
        timestamp created_at
        timestamp processed_at
    }

    PROVIDER_EVENT {
        int id PK
        string provider_event_id UK
        string provider_call_id
        string event_type
        text payload
        timestamp received_at
    }

    SAFETY_DECISION_RECORD {
        int id PK
        int campaign_id FK
        int requested_calls
        int approved_calls
        string decision
        string reason
        int available_agents
        int ringing_calls
        timestamp created_at
    }
```

---

## 2. Agent Finite State Machine (FSM)

```mermaid
stateDiagram-v2
    [*] --> OFFLINE : Agent Registration

    OFFLINE --> AVAILABLE : Agent Login / Heartbeat
    AVAILABLE --> RESERVED : Atomic Reservation
    AVAILABLE --> PAUSED : Agent Breaks
    AVAILABLE --> OFFLINE : Agent Logout / Heartbeat Timeout

    PAUSED --> AVAILABLE : Resume Work
    PAUSED --> OFFLINE : Logout

    RESERVED --> DIALING : Call Dispatched
    RESERVED --> AVAILABLE : Dispatch Cancelled / Recovery Sweep
    RESERVED --> OFFLINE : Heartbeat Timeout / Disconnect

    DIALING --> CONNECTED : Borrower Answered & Bridged
    DIALING --> AVAILABLE : Call Unanswered / Busy / Failed
    DIALING --> OFFLINE : Heartbeat Timeout

    CONNECTED --> WRAP_UP : Call Ended by Borrower/Agent
    CONNECTED --> OFFLINE : Sudden Network Drop

    WRAP_UP --> AVAILABLE : Post-Call Work Complete
    WRAP_UP --> PAUSED : Break After Call
    WRAP_UP --> OFFLINE : Logout

    OFFLINE --> [*]
```

### Agent Transition Invariants:
1. `AVAILABLE` is the **only** state eligible for new call reservations.
2. An agent cannot transition from `OFFLINE` directly to `RESERVED` or `CONNECTED`.
3. If heartbeat is missed for $> 45$ seconds, background recovery autonomously transitions agent to `OFFLINE`.

---

## 3. Call Finite State Machine (FSM)

```mermaid
stateDiagram-v2
    [*] --> QUEUED : Candidate Identified
    QUEUED --> RESERVED : Atomic Agent & Lead Pair
    QUEUED --> CANCELLED : Campaign Paused / Lead Purged

    RESERVED --> INITIATED : Telecom Dispatch Accepted
    RESERVED --> CANCELLED : Worker Crash Sweep / Reservation Timeout
    RESERVED --> FAILED : Carrier Initiation Rejected

    INITIATED --> RINGING : 180 Ringing Webhook Received
    INITIATED --> ANSWERED : 200 OK Early Answer Webhook
    INITIATED --> FAILED : Busy / Network Congestion / Timeout
    INITIATED --> CANCELLED : Recovery Cancel

    RINGING --> ANSWERED : Borrower Picked Up Handset
    RINGING --> FAILED : No Answer / Unreachable / Rejected
    RINGING --> CANCELLED : In-Flight Timeout

    ANSWERED --> CONNECTED : Eligible Agent Assigned & Audio Bridged
    ANSWERED --> CANCELLED : ZERO-ORPHAN RULE - No Agent Available!
    ANSWERED --> FAILED : Audio Bridge Media Failure

    CONNECTED --> COMPLETED : Normal Call Hangup
    CONNECTED --> FAILED : Mid-Call Network Drop

    COMPLETED --> [*] : Terminal State
    FAILED --> [*] : Terminal State
    CANCELLED --> [*] : Terminal State
```

### Call Transition Invariants:
1. **Ordinal Rank Protection:** State changes must monotonically advance along `STATE_RANK` ($0 \to 1 \to 2 \to 3 \to 4 \to 5 \to 6$). Backward events (e.g. `RINGING` [Rank 3] after `ANSWERED` [Rank 4]) are dropped.
2. **Terminal State Immutability:** `{COMPLETED, FAILED, CANCELLED}` are absorbing terminal states. No event can transition a call out of a terminal state.
3. **Zero-Orphan Enforcement:** Transition to `CONNECTED` strictly requires an eligible assigned agent. If the agent went offline during ringing, the call immediately enters `CANCELLED` with compliance disposition `SAFETY_ABANDONED_NO_ELIGIBLE_AGENT`.
