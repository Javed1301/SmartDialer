# SmartDialer State Machines Specification

> **Formal Finite State Machine Specifications for Agent and Call Lifecycles, Ordinal Progression Rankings, Concurrency Invariants, and Safety Quarantine Protocols**

---

## 1. Executive Overview

In an automated outbound telephony platform, race conditions between worker nodes and out-of-order webhook deliveries from telecom carriers can cause severe state corruption. To ensure deterministic safety:
1. Both **Agent** and **Call** lifecycles are modeled as formal Finite State Machines (FSMs) with explicit transition matrices.
2. In-flight and ambiguous calls are protected by a physical partial unique index (`idx_calls_active_agent`).
3. Outbound carrier events are evaluated against a **monotonic ordinal rank** to reject stale or regressive webhook deliveries.
4. Ambiguous provider outcomes (`SUBMISSION_UNKNOWN`, `CANCEL_REQUESTED`) strictly retain agent occupancy via quarantined states until authoritative evidence of call termination is confirmed.

---

## 2. Agent Finite State Machine

The Agent FSM governs agent availability, reservation leases, active call bridging, and quarantine containment.

### 2.1 Agent State Catalog

| State | Description | Occupancy Status | Reservation Allowed? |
| :--- | :--- | :--- | :--- |
| `OFFLINE` | Agent is logged out or disconnected. | Inactive | No |
| `AVAILABLE` | Agent is logged in, healthy, and eligible for call allocation. | Free | Yes (if heartbeat $< 45\text{s}$) |
| `RESERVED` | Agent is reserved for an outbound call under a 30s lease. | Reserved | No |
| `DIALING` | Outbound call has been dispatched and is currently ringing. | Busy | No |
| `BRIDGING` | Borrower handset answered; 5-point bridge validation in progress. | Busy | No |
| `CONNECTED` | Two-way audio bridge established between agent and borrower. | Busy | No |
| `WRAP_UP` | Call terminated; agent is completing post-call notes / disposition. | Busy | No |
| `PAUSED` | Agent is logged in but on break (unavailable for dialing). | Inactive | No |
| `AGENT_OCCUPANCY_UNKNOWN` | **Quarantined:** Bound call outcome is ambiguous (e.g. carrier timeout). | Quarantined | **Strictly No** |

### 2.2 Agent Mermaid State Diagram

```mermaid
stateDiagram-v2
    [*] --> OFFLINE
    OFFLINE --> AVAILABLE: Login / Go Online

    AVAILABLE --> RESERVED: Call Allocator CAS Reservation
    AVAILABLE --> PAUSED: Break Requested
    AVAILABLE --> OFFLINE: Logout / Session Close

    RESERVED --> DIALING: Provider Accepts Call Leg
    RESERVED --> AVAILABLE: Pre-Dispatch Cancel / Lease Sweep
    RESERVED --> AGENT_OCCUPANCY_UNKNOWN: Carrier Submission Timeout
    RESERVED --> OFFLINE: Heartbeat Stale (> 45s)

    DIALING --> BRIDGING: Borrower Answers & Bridge Validated
    DIALING --> AVAILABLE: Call Failed / Busy / No-Answer
    DIALING --> AGENT_OCCUPANCY_UNKNOWN: Carrier Connection Dropped Mid-Ring
    DIALING --> OFFLINE: Heartbeat Stale (> 45s)

    BRIDGING --> CONNECTED: Carrier Confirms Audio Established
    BRIDGING --> AVAILABLE: Bridge Failed (Clean Release)
    BRIDGING --> DIALING: Bridge Rollback / Retry
    BRIDGING --> AGENT_OCCUPANCY_UNKNOWN: Bridge Timeout / Provider Ambiguity
    BRIDGING --> OFFLINE: Disconnect Mid-Bridge

    CONNECTED --> WRAP_UP: Call Terminated (Hangup)
    CONNECTED --> OFFLINE: Emergency Disconnect

    WRAP_UP --> AVAILABLE: Disposition Submitted
    WRAP_UP --> PAUSED: Break After Wrap-Up
    WRAP_UP --> OFFLINE: Logout

    PAUSED --> AVAILABLE: Resume Work
    PAUSED --> OFFLINE: Logout

    AGENT_OCCUPANCY_UNKNOWN --> BRIDGING: Late Answer Matches Quarantined Agent
    AGENT_OCCUPANCY_UNKNOWN --> AVAILABLE: Authoritative Termination Confirmed
    AGENT_OCCUPANCY_UNKNOWN --> OFFLINE: Manual Administrative Release
```

### 2.3 Agent Transition Rules & Triggers

| Transition | Trigger Event | Authoritative Component | Preconditions & Invariants |
| :--- | :--- | :--- | :--- |
| `AVAILABLE -> RESERVED` | Dialer allocation cycle | `CallAllocator` | Heartbeat must be $< 45\text{s}$ fresh. Enforced via atomic CAS. Sets 30s reservation lease. |
| `RESERVED -> DIALING` | Provider HTTP 200/202 | `OutboxDispatcher` | Telecom provider accepted session initiation. |
| `RESERVED -> AVAILABLE` | Lease timeout or abort | `RecoveryService` | Occurs only if call was cancelled pre-dispatch or worker crashed before provider call. |
| `RESERVED -> AGENT_OCCUPANCY_UNKNOWN` | HTTP timeout on dispatch | `OutboxDispatcher` | Provider call timed out. Agent is quarantined to prevent double-dialing. |
| `DIALING -> BRIDGING` | Handset answer event | `ProviderEventProcessor` | 5-point validation: Agent assigned, status valid, heartbeat fresh, campaign active, 0 conflicting calls. |
| `DIALING -> AVAILABLE` | Call failed / busy / no-answer | `ProviderEventProcessor` | Authoritative provider failure webhook received. |
| `BRIDGING -> CONNECTED` | Audio bridge confirmed | `ProviderEventProcessor` | Provider confirms bidirectional RTP media audio stream active. |
| `CONNECTED -> WRAP_UP` | Borrower or agent hung up | `ProviderEventProcessor` | Normal call completion event received. |
| `WRAP_UP -> AVAILABLE` | Wrap-up completed | `AgentService` | Post-call disposition saved. Agent returns to pool. |
| `AGENT_OCCUPANCY_UNKNOWN -> AVAILABLE` | Carrier confirmed termination | `RecoveryService` | Authoritative REST query confirms call never connected or has terminated. |

---

## 3. Call Finite State Machine

The Call FSM manages the full lifecycle of an outbound telephony attempt, from initial queuing to terminal disposition.

### 3.1 Call State Catalog

| State | Classification | Description |
| :--- | :--- | :--- |
| `QUEUED` | Initial | Call record created in campaign queue; pending reservation. |
| `RESERVED` | Active / In-Flight | Agent and borrower reserved; awaiting outbox dispatch. |
| `INITIATED` | Active / In-Flight | Provider accepted call initiation; carrier dialing started. |
| `SUBMISSION_UNKNOWN` | Ambiguous Active | Dispatch HTTP request timed out; carrier status unknown. |
| `CANCEL_REQUESTED` | Ambiguous Active | Cancellation sent to carrier; awaiting confirmed termination. |
| `RECONCILIATION_REQUIRED` | Ambiguous Active | Background worker querying provider to resolve ambiguity. |
| `RECONCILIATION_ESCALATED` | Quarantined Active | Automated resolution failed; requires supervisor intervention. |
| `RINGING` | Active / In-Flight | Handset is ringing on borrower side (SIP 180/183). |
| `ANSWERED` | Active / In-Flight | Handset answered; pre-bridge 5-point validation underway. |
| `BRIDGING` | Active / In-Flight | Bridge authorized and claimed in DB; carrier bridge executing. |
| `CONNECTED` | Active / In-Flight | Provider confirmed two-way audio established. |
| `COMPLETED` | **Terminal Absorbing** | Call ended cleanly (borrower or agent hung up). |
| `FAILED` | **Terminal Absorbing** | Call failed (busy, unreachable, invalid number, error). |
| `CANCELLED` | **Terminal Absorbing** | Call authoritatively confirmed cancelled/terminated by carrier. |

### 3.2 Call Mermaid State Diagram

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RESERVED: Agent & Lead Reserved
    QUEUED --> CANCEL_REQUESTED: Campaign Stop Requested
    QUEUED --> CANCELLED: Pre-Dispatch Lead Purge

    RESERVED --> INITIATED: Outbox Dispatched to Provider
    RESERVED --> SUBMISSION_UNKNOWN: Provider HTTP Timeout
    RESERVED --> FAILED: Allocation Aborted / Invalid Lead
    RESERVED --> CANCEL_REQUESTED: Worker Abort Requested
    RESERVED --> CANCELLED: Pre-Dispatch Worker Crash Sweep

    SUBMISSION_UNKNOWN --> RECONCILIATION_REQUIRED: Background Reconciler Enqueued
    SUBMISSION_UNKNOWN --> RINGING: Carrier Webhook Arrives
    SUBMISSION_UNKNOWN --> ANSWERED: Carrier Answer Webhook Arrives
    SUBMISSION_UNKNOWN --> COMPLETED: Carrier Reports Hangup
    SUBMISSION_UNKNOWN --> FAILED: Carrier Reports Network Failure
    SUBMISSION_UNKNOWN --> CANCELLED: Carrier Confirms Call Never Existed

    RECONCILIATION_REQUIRED --> RINGING: Carrier Query Confirms In-Flight
    RECONCILIATION_REQUIRED --> ANSWERED: Carrier Query Confirms Answered
    RECONCILIATION_REQUIRED --> COMPLETED: Carrier Query Confirms Completed
    RECONCILIATION_REQUIRED --> FAILED: Carrier Query Confirms Failed
    RECONCILIATION_REQUIRED --> CANCELLED: Carrier Confirms Definitive Cancellation
    RECONCILIATION_REQUIRED --> RECONCILIATION_ESCALATED: Max Reconciliation Attempts Exceeded

    RECONCILIATION_ESCALATED --> FAILED: Manual Operator Resolution
    RECONCILIATION_ESCALATED --> CANCELLED: Manual Operator Termination

    INITIATED --> RINGING: SIP 180/183 Ringing Webhook
    INITIATED --> ANSWERED: Early SIP 200 OK
    INITIATED --> COMPLETED: Immediate Hangup
    INITIATED --> FAILED: Network / Carrier Failure
    INITIATED --> CANCEL_REQUESTED: Operator Cancel

    RINGING --> ANSWERED: Borrower Picks Up Handset
    RINGING --> COMPLETED: Ring Timeout / Hangup
    RINGING --> FAILED: Busy Signal / No Answer / Network Error
    RINGING --> CANCEL_REQUESTED: Operator Cancel / Agent Dropped

    ANSWERED --> BRIDGING: 5-Point Bridge Validation Passed
    ANSWERED --> CANCEL_REQUESTED: Zero-Orphan Abort (Agent Ineligible)
    ANSWERED --> COMPLETED: Borrower Hung Up Before Bridge
    ANSWERED --> FAILED: Media Bridge Handshake Error

    BRIDGING --> CONNECTED: Carrier Confirms Bidirectional Audio
    BRIDGING --> CANCEL_REQUESTED: Bridge Timeout / Worker Abort
    BRIDGING --> FAILED: Carrier Bridge Failed

    CANCEL_REQUESTED --> CANCELLED: Carrier Confirms Definitive Termination
    CANCEL_REQUESTED --> RECONCILIATION_REQUIRED: Cancellation Lookup Pending
    CANCEL_REQUESTED --> COMPLETED: Borrower Hung Up Before Cancel Took Effect
    CANCEL_REQUESTED --> FAILED: Carrier Reports Call Failed

    CONNECTED --> COMPLETED: Normal Hangup
    CONNECTED --> FAILED: Mid-Call Audio Drop

    COMPLETED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

### 3.3 Ordinal Progression Ranking & Out-of-Order Webhook Protection

Telecom carriers cannot guarantee webhook delivery order over public internet connections. A carrier may deliver `COMPLETED` before `RINGING` or `ANSWERED`.

To protect data integrity, SmartDialer enforces a **monotonic ordinal rank**:

$$\text{STATE\_RANK} = \{ \text{QUEUED}: 0, \text{RESERVED}: 1, \text{INITIATED}: 2, \text{RINGING}: 3, \text{ANSWERED}: 4, \text{BRIDGING}: 5, \text{CONNECTED}: 6, \text{COMPLETED}: 7, \text{FAILED}: 7, \text{CANCELLED}: 7 \}$$

**Ranking Invariant:**
- If an incoming event has $\text{Rank}(S_{\text{event}}) \le \text{Rank}(S_{\text{current}})$, the event is detected as stale or duplicate and safely **ignored**.
- Once a call transitions to a rank-7 terminal state (`COMPLETED`, `FAILED`, `CANCELLED`), it is immutable: **no event can resurrect a terminal call**.

---

## 4. Critical Safety & Invariant Explanations

### 4.1 Why `SUBMISSION_UNKNOWN` Cannot Be Treated as a Normal Failure
When an HTTP request to a telecom provider times out, two mutually exclusive real-world states exist:
1. The packet never reached the provider, and no call was initiated.
2. The packet reached the provider, the provider initiated dialing across the PSTN, and only the response HTTP packet was dropped.

**The Catastrophic Failure Case:**  
If the system treats `SUBMISSION_UNKNOWN` as a normal failure (`FAILED`) and releases the reserved agent back to `AVAILABLE`:
- The provider may dial the borrower handset.
- The borrower picks up the phone.
- The carrier sends an `ANSWERED` webhook.
- Meanwhile, the agent was re-allocated to a second call.
- The borrower is connected to dead air, creating an **illegal orphan answered call** and regulatory violation.

**The SmartDialer Solution:**  
`SUBMISSION_UNKNOWN` is an active state. The bound agent is quarantined into `AGENT_OCCUPANCY_UNKNOWN`. The agent cannot take another call until the reconciliation background daemon proves that the call was definitively terminated.

### 4.2 Why `CANCEL_REQUESTED` Is Not Equivalent to `CANCELLED`
Issuing an HTTP `DELETE /calls/{id}` or carrier cancellation request does not instantaneously abort a phone call in progress across the PSTN. The cancellation signal must propagate through telecom softswitches, transit carriers, and the borrower's local cellular base station.

Between sending the cancel request and carrier confirmation, the borrower may pick up the receiver. Treating `CANCEL_REQUESTED` as `CANCELLED` prematurely releases the agent. If the borrower answered during that transit window, an orphan call is generated.

**Safety Rule:** The call must remain in `CANCEL_REQUESTED` and the agent remains quarantined until the carrier returns an authoritative HTTP response or webhook confirming that the telephony session has been definitively terminated.

### 4.3 Why Lease Expiry Does Not Prove a Provider Operation Stopped
Database leases (e.g. `reservation_lease_expires_at = 30s`) prevent orphaned locks when an internal application worker crashes. However:
- A database lease expiry only proves that the internal worker stopped refreshing its lock.
- It proves **nothing** about the external telecom network. The carrier may still be ringing the borrower handset.

Therefore, lease expiry allows the `RecoveryService` to claim ownership of the record, but the service must query or cancel the telecom carrier before releasing the agent.

### 4.4 Why Unresolved Calls Retain Agent Occupancy
In collections operations, compliance penalties for orphan calls are existential, whereas keeping an agent idle for a few seconds during carrier reconciliation carries trivial financial cost.

SmartDialer enforces the conservative principle of safety:  
**An agent's occupancy is never released on an assumption.** Every unresolved call (`SUBMISSION_UNKNOWN`, `RECONCILIATION_REQUIRED`, `RECONCILIATION_ESCALATED`, `CANCEL_REQUESTED`) retains its agent binding in the relational database.

### 4.5 What Authoritative Evidence Permits an Agent to Become Available
An agent in `RESERVED`, `DIALING`, `BRIDGING`, or `AGENT_OCCUPANCY_UNKNOWN` may only transition back to `AVAILABLE` under four strict conditions:
1. **Pre-Dispatch Clean Cancellation:** The call was aborted prior to any network packet being transmitted to the telecom carrier.
2. **Authoritative Carrier Hangup/Failure Webhook:** The carrier delivers an authenticated `COMPLETED`, `FAILED`, or `BUSY` event referencing that specific call ID.
3. **Carrier Status Verification:** An active REST query from the `RecoveryService` to the carrier API returns a definitive status code (`COMPLETED`, `NOT_FOUND`, `FAILED`).
4. **Authoritative Cancellation Confirmation:** The carrier explicitly acknowledges that a cancel command has executed and the PSTN leg is severed (`CONFIRMED_TERMINATED`).
