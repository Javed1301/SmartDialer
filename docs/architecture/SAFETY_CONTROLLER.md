# Independent Safety Controller
## SmartDialer — Deterministic Authorization Gatekeeper Specification

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Architectural Role & Boundary

The **Independent Safety Controller** is the most critical compliance component in SmartDialer. 

Telephony dialers face an existential business risk: **Call Abandonment**. When a predictive pacing engine over-estimates borrower answers or when multiple borrowers answer simultaneously, a connected borrower is greeted by silence because no agent is free. Under FTC, FCC, and financial collections compliance regulations (e.g. TCPA), abandoned calls carry severe statutory fines and brand destruction.

### Non-Bypassable Architectural Invariant:
> **The Predictive Pacing Engine is strictly decoupled and advisory.**
> The Pacing Engine has **no network access, no provider client, and no authority to invoke the Call Allocator.**
> Every proposed call batch **MUST** be presented to the `SafetyController`. Only calls explicitly authorized by the Safety Controller may be passed to the `CallAllocator`.

```
[ Pacing Engine ] --(Advisory Proposal: 45 calls)--> [ SAFETY CONTROLLER ]
                                                                |
                                                (Authoritative Live DB Query)
                                                                |
                                             [ Clamped / Approved: 12 calls ]
                                                                |
                                                                v
                                                     [ Call Allocator ]
```

---

## 2. Deterministic Safety Invariants

The Safety Controller evaluates proposed batches against six hard, mathematical invariants:

1. **The Zero-Orphan Invariant:** Under no condition may a call be marked `CONNECTED` without an assigned, verified, eligible agent.
2. **The Hard Overdial Ceiling:** In predictive mode, total in-flight calls ($C_r + \text{Approved}$) shall never exceed $\min(M_{\text{campaign}} - A_c, \; A_a \times 3.0)$.
3. **The Progressive Fallback Invariant:** If carrier circuit breaker is `OPEN`, carrier failure rate $> 15\%$, or recent abandonment rate $> 3\%$, the controller forces **PROGRESSIVE_FALLBACK** (allocating at most $A_a$ calls 1:1).
4. **The Agent Drop Emergency Invariant:** If available agents drop by $\ge 30\%$ within a 15-second sliding window, the controller commands an immediate **REJECT** (0 calls approved) until ringing traffic settles.
5. **The Headroom Ceiling:** Approved calls shall never exceed the campaign's remaining concurrency quota: $M_{\text{campaign}} - (C_r + A_c)$.
6. **No LLM in the Safety Path:** Safety evaluation is 100% deterministic code executing boolean and arithmetic bounds. No generative AI or probabilistic model may authorize call allocations.

---

## 3. Evaluation Logic & Decision Flow

```mermaid
flowchart TD
    Start[Receive Proposal: N Calls] --> C1{Check 1: Sudden Agent Drop >= 30% in 15s?}
    C1 -- Yes --> R1[REJECT: 0 Calls Approved<br/>Reason: Emergency Agent Drop]
    C1 -- No --> C2{Check 2: Carrier Circuit Breaker Open OR Error > 15%?}
    C2 -- Yes --> FB1[PROGRESSIVE_FALLBACK<br/>Approved = min N, Available Agents<br/>Reason: Carrier Degradation]
    C2 -- No --> C3{Check 3: Recent Abandon Rate > 3% on >= 10 calls?}
    C3 -- Yes --> FB2[PROGRESSIVE_FALLBACK<br/>Approved = min N, Available Agents<br/>Reason: Abandon Rate Breach]
    C3 -- No --> C4{Check 4: Campaign Headroom Exhausted?}
    C4 -- Yes --> R2[REJECT: 0 Calls Approved<br/>Reason: Campaign Concurrency Reached]
    C4 -- No --> C5{Check 5: Proposal > Hard Safety Cap?}
    C5 -- Yes --> RED[REDUCE: Clamp to Allowed Cap<br/>Approved = Headroom Cap]
    C5 -- No --> APP[APPROVE: Approved = N Calls<br/>Reason: All Safety Checks Cleared]
```

---

## 4. Safety Controller Interface & Contracts

```python
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

class SafetyDecision(str, Enum):
    APPROVE = "APPROVE"
    REDUCE = "REDUCE"
    REJECT = "REJECT"
    PROGRESSIVE_FALLBACK = "PROGRESSIVE_FALLBACK"

@dataclass(frozen=True)
class SafetyEvaluationResult:
    campaign_id: int
    requested_calls: int
    approved_calls: int
    decision: SafetyDecision
    reason: str
    effective_mode: str
    available_agents: int
    active_ringing_calls: int
    connected_calls: int
    timestamp: datetime

class SafetyController:
    def __init__(self, circuit_breaker: ProviderCircuitBreaker):
        self.circuit_breaker = circuit_breaker

    def evaluate(
        self,
        proposed_calls: int,
        campaign: Campaign,
        live_state: LiveDialerState
    ) -> SafetyEvaluationResult:
        ...
```

---

## 5. Audit Trail & Verification Tests

Every decision generates an immutable record in `safety_decision_records`:
- `id`, `campaign_id`, `requested_calls`, `approved_calls`, `decision`, `reason`, `agent_count_at_eval`, `ringing_count_at_eval`, `created_at`.

### Mandatory Verification Tests:
1. `test_insane_proposal_clamped_to_safety_bound`: Pacing engine proposes 10,000 calls with 5 available agents. Assert approved $\le 15$ ($3\times$ cap) and decision is `REDUCE`.
2. `test_provider_failure_forces_progressive_fallback`: Set provider failure rate to 20%. Assert decision is `PROGRESSIVE_FALLBACK` and approved calls $\le$ live available agents.
3. `test_sudden_agent_drop_triggers_zero_dialing`: Simulate 100 agents dropping to 50 in 5 seconds. Assert decision is `REJECT` with 0 calls approved.
4. `test_zero_orphan_enforced_under_mass_answer`: 10 ringing calls answer simultaneously when only 1 agent is free. Assert 1 call bridged to `CONNECTED`, 9 calls immediately cancelled with compliance reason `SAFETY_ABANDONED`, and 0 orphan calls created.
