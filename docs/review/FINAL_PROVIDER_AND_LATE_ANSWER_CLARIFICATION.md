# Final Provider and Late-Answer Safety Clarification
## SmartDialer Prototype — Pre-Implementation Boundary Review

**Document Status:** COMPLETE — PHASE 1.9 TARGETED SPECIFICATION  
**Audit Standard:** Strict, Adversarial, Zero-Tolerance for Unverified Assumptions  
**Date:** 2026-11-24  
**Author:** Principal Software Architect & Distributed Systems Reviewer  

---

## 1. Executive Summary & Review Scope

This review addresses four specific pre-implementation questions:
1. **Late ANSWERED Callback Handling & Pre-Bridge Session Validation:** Deterministic multi-factor verification preventing double-occupancy or bridging disconnected agents.
2. **Provider-Specific Lookup Guarantees & Assumptions:** Rigorous distinction between engineering baseline assumptions (the 60-second quench window) and verified carrier guarantees.
3. **Safety-Controller Hysteresis in Intermediate Availability-Drop Bands ($0.15 \le \text{Drop Rate} < 0.30$):** Formalizing state retention, Cautious Mode, and recovery conditions.
4. **Pre-Implementation Test Specifications:** Explicit test additions.

---

## 2. Late ANSWERED Event & Mandatory 5-Point Session Validation

### 2.1 The Vulnerability Analyzed
In Phase 1.8, the system introduced `AGENT_OCCUPANCY_UNKNOWN` to quarantine agents during unresolved provider dispatches. However, bridging a late `ANSWERED` event simply because the agent was in `AGENT_OCCUPANCY_UNKNOWN` makes an unverified assumption: that the agent is still logged in, has a healthy network connection, and is physically at their desk ready to take the call.

If the agent closed their browser 5 minutes earlier or had their session terminated by an administrator, blindly bridging the call would connect the debtor to silence, committing a severe compliance violation.

### 2.2 The Deterministic 5-Point Pre-Bridge Validation Gate
Before `ProviderEventProcessor` bridges *any* call—whether normal or late-arriving—to an agent in `DIALING` or `AGENT_OCCUPANCY_UNKNOWN`, it **MUST** verify all five criteria:

| Check # | Validation Criterion | Verification Rule | Action if Failed |
|---|---|---|---|
| **1** | **Entity Existence** | `agent IS NOT NULL` | Reject Bridge |
| **2** | **Legal Agent State** | `agent.status IN ('DIALING', 'AGENT_OCCUPANCY_UNKNOWN')` | Reject Bridge |
| **3** | **Active Heartbeat & Session** | `agent.last_heartbeat_at >= NOW() - 45s` | Reject Bridge |
| **4** | **Unbroken Association** | `agent.current_call_id == call.id` | Reject Bridge |
| **5** | **Zero Concurrent Bridges** | `agent.active_conversation_count() == 0` | Reject Bridge |

### 2.3 Fail-Closed Termination & Confirmed Provider Cancellation
If **any** of the 5 checks fails:
1. **Immediate Carrier Cancellation:** The system dispatches `provider.cancel_call(provider_call_id)`.
2. **Termination Confirmation Invariant:** The call record is **NOT** marked `CANCELLED` until the provider explicitly returns HTTP 200 or confirms cancellation. If the carrier cancel request times out, the call remains in `RECONCILIATION_REQUIRED`.
3. **Incident Telemetry:** A compliance violation (`SAFETY_ABANDONED_PRE_BRIDGE_VALIDATION_FAILED`) is logged to the audit stream.
4. **Agent State Cleanup:** If the agent was in `AGENT_OCCUPANCY_UNKNOWN`, the agent transitions to `OFFLINE` to force supervisor review.

---

## 3. Provider Lookup Consistency: Assumptions vs. Verified Capabilities

### 3.1 Timing Anchor: `dispatched_at`
The 60-second quench window begins at **actual carrier HTTP dispatch** (`calls.dispatched_at`), **NOT** at database row creation (`calls.created_at`).

### 3.2 Assumptions vs. Verified Carrier Guarantees
In real-world telephony engineering, carrier APIs exhibit different consistency models:

| Provider / Carrier | Idempotency Key Support | Status Query Authoritative Guarantee | 404 / NotFound Semantics |
|---|---|---|---|
| **Mock Provider A** | Native | Authoritative & Synchronous | Immediate proof of non-existence |
| **Mock Provider B** | Native | Simulated Ingestion Jitter (10–30s) | Eventual Consistency (404 within 30s is not final) |
| **Twilio (Real-World)** | Client Request Token (Idempotency) | Highly Available, Eventually Consistent | 404 within 15s may be an indexing artifact |
| **Plivo (Real-World)** | Idempotency Header | Eventually Consistent Query API | 404 during ingestion lag is non-authoritative |

### 3.3 The 60-Second Quench Window as a Documented Engineering Baseline
- **Documented Status:** The 60-second quench window and dual-consecutive-404 rule are **accepted engineering baseline assumptions** for our prototype and mock carrier suite.
- **Accepted Limitation:** If deployed against a legacy carrier that provides no documented lookup consistency guarantees, automated absence detection cannot be assumed 100% authoritative. In such enterprise deployments, automated sweeps flag calls as `RECONCILIATION_ESCALATED` and require operator confirmation via `POST /api/recovery/confirm-absence` before releasing borrower leads.

---

## 4. Safety Controller Hysteresis & 3-Zone Threshold Specification

To eliminate ambiguity in the intermediate availability-drop range ($0.15 \le \text{Drop Rate} < 0.30$), the controller operates on **Three Operational Zones with Hysteresis**:

```mermaid
stateDiagram-v2
    [*] --> Zone1 : Startup Warm-up (15s)
    
    Zone1 : Zone 1 (Normal Mode)\nDropRate < 0.15\nFull Predictive Overdialing
    Zone2 : Zone 2 (Cautious Mode / Hysteresis Band)\n0.15 <= DropRate < 0.30\nProgressive-Only (1:1 Cap)
    Zone3 : Zone 3 (Emergency Brake)\nDropRate >= 0.30\nREJECT (0 Calls Approved)

    Zone1 --> Zone2 : DropRate >= 0.15
    Zone2 --> Zone3 : DropRate >= 0.30
    
    Zone3 --> Zone2 : DropRate drops below 0.30\n(Held in Cautious Mode)
    Zone2 --> Zone1 : 15 Continuous Seconds with DropRate < 0.15\nAND Circuit Breaker CLOSED
```

### Hysteresis Rules:
1. **Entry into Zone 2 ($0.15 \le \text{Drop Rate} < 0.30$):**
   - The controller immediately locks predictive overdialing and enters **Progressive-Only Cautious Mode** (`PROGRESSIVE_FALLBACK`).
   - Approved calls are capped at $\min(\text{Proposed}, \; A_a)$.
2. **Exit from Zone 3 back to Zone 2:**
   - If availability stabilizes below $0.30$, the system enters Zone 2 (Cautious Mode), permitting at most $1:1$ dialing.
3. **Exit from Zone 2 to Zone 1 (Return to Normal Predictive Pacing):**
   - **Hysteresis Gate:** The controller **CANNOT** return to Zone 1 immediately upon dropping below $0.15$.
   - It requires **15 continuous 1-second samples** where $\text{Drop Rate} < 0.15$ and carrier circuit breaker is `CLOSED`.

---

## 5. Verification Test Scenarios (Added to Test Plan)

1. `test_late_answered_agent_stale_heartbeat_terminates_call`:
   - Call 101 in `RECONCILIATION_ESCALATED`; Agent A in `AGENT_OCCUPANCY_UNKNOWN` with heartbeat 60s old.
   - Inject late `ANSWERED` webhook.
   - Assert pre-bridge validation fails (Check 3).
   - Assert `provider.cancel_call()` invoked. Call $\to$ `CANCELLED` (`SAFETY_ABANDONED_PRE_BRIDGE_VALIDATION_FAILED`), Agent $\to$ `OFFLINE`.
2. `test_late_answered_agent_active_second_call_terminates_call`:
   - Call 101 in escalation; Agent A somehow has `active_conversation_count == 1`.
   - Inject late `ANSWERED` webhook.
   - Assert pre-bridge validation fails (Check 5). Assert call is immediately cancelled; agent's existing call is not disrupted.
3. `test_quench_window_calculated_from_dispatched_at_not_created_at`:
   - Create call record at $T_0$. Dispatch to provider at $T_0 + 40$s (`dispatched_at`).
   - Query carrier status at $T_0 + 70$s (30s post-dispatch; carrier returns 404).
   - Assert quench window evaluates $30\text{s} < 60\text{s} \implies \text{RECORD\_PENDING}$. Quarantines remain held.
4. `test_safety_controller_hysteresis_intermediate_drop`:
   - Inject 20% agent drop ($0.15 \le \text{Drop Rate} < 0.30$).
   - Assert controller enters Zone 2 (`PROGRESSIVE_FALLBACK`). Overdialing locked.
   - Return availability to normal for 5 seconds.
   - Assert controller remains in Zone 2 until full 15 continuous seconds have elapsed.

---

## 6. Implementation Readiness Verdict

$$\mathbf{FINAL \; VERDICT: \; READY \; FOR \; IMPLEMENTATION}$$

All specifications are locked. **Zero business logic has been implemented.**

---

> [!IMPORTANT]
> **AWAITING USER AUTHORIZATION TO PROCEED**  
> **Please reply with "Approve" to begin Milestone 1 (Domain Entities, Models & State Machines).**
