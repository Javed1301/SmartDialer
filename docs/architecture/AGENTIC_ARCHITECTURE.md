# Agentic Supervisory Architecture
## SmartDialer — De-Scoped Out-of-Band Explainability & Supervisory Architecture

**Document Version:** 1.1.0 (POST-AUDIT REVISED)  
**Date:** 2026-11-24  

---

## 1. Architectural Role & Strict Boundary

Following Phase 1.5 audit findings, the Agentic AI scope has been **de-scoped from an autonomous multi-agent platform to a single out-of-band PacingExplainer and Supervisory Telemetry Assistant**.

### Architectural Invariant:
> **The Agentic AI layer is strictly OUT-OF-BAND and ADVISORY.**
> Autonomous agents or LLMs have **NO AUTHORITY** to place calls, cancel calls, authorize safety decisions, alter state machines, or override database transactions.
> All safety-critical, time-sensitive operations (heartbeat monitoring, recovery sweeps, circuit breakers, allocation) are handled exclusively by **deterministic Python background services**.

```
[ Deterministic Dialing Core ] ===(Emits Telemetry Logs)===> [ PacingDecisionRecord Table ]
                                                                      |
                                                          (Read-Only Telemetry Query)
                                                                      |
                                                                      v
                                                    [ PacingExplainer Agent (Out-of-Band) ]
                                                                      |
                                                           (Markdown Narrative)
                                                                      |
                                                                      v
                                                    [ Call Center Supervisor Cockpit ]
```

---

## 2. Component Scope Classification

| Capability / Agent | Original Proposed Scope | Revised Scope | Justification |
|---|---|---|---|
| **Campaign Supervisor** | Autonomous agent coordinating campaigns | **Deterministic Dashboard Metrics** | Replaced by standard SQL aggregations (`count_by_status`). No LLM needed. |
| **Pacing Analyst** | Autonomous agent adjusting pacing $\alpha$ | **`PacingExplainer` Helper (RETAINED)** | Generates structured human-readable explanations of pacing decisions for compliance officers. |
| **Provider Health Agent** | Autonomous agent shifting carrier traffic | **Deterministic `ProviderCircuitBreaker`** | Carrier degradation must trip in <5ms. Standard sliding-window circuit breaker is faster and safer than LLM reasoning. |
| **Recovery & Reconciliation** | Autonomous agent triggering recovery | **Deterministic `RecoveryService`** | Sweeping stale leases and orphan calls requires strict ACID SQL transactions, not probabilistic AI. |
| **Compliance & Safety Agent** | Autonomous agent monitoring invariants | **Deterministic Audit Log + Alerts** | Invariants are checked deterministically in code. Audit records are logged directly to SQL. |

---

## 3. PacingExplainer Specification

### 3.1 Responsibility
Inspects recent `PacingDecisionRecord` entries and outputs structured, human-readable explanations for operational audits and technical interviews.

### 3.2 Interface & Method Signatures
```python
from dataclasses import dataclass
from typing import Dict, Any

@dataclass(frozen=True)
class PacingExplanation:
    decision_id: int
    summary: str
    detailed_reasoning: str
    key_limiting_factor: str
    suggested_human_action: str

class PacingExplainer:
    def explain_decision(self, record: Dict[str, Any]) -> PacingExplanation:
        """
        Analyzes pacing decision inputs (available agents, ringing calls,
        EWMA answer rate, provider latency) and produces an explainable narrative.
        """
        ...
```

### 3.3 Example Output
```markdown
### Pacing Explanation for Cycle #4102 (Campaign: Collections Tier 1)
- **Decision:** Proposed 16 calls, Approved 16 calls (`APPROVE`).
- **Pacing Math:**
  - 10 idle agents + 4.1 expected freed agents during ring time = 14.1 total capacity.
  - 5 ringing calls at 50% answer rate = 2.5 pending expected answers.
  - Net capacity = 11.6 agents. Raw proposal = 23.2 calls.
  - Safety multipliers (85% margin, 90% confidence) scaled proposal to 16 calls.
- **Safety Boundary:** Checked provider health (0.2% error rate) and agent drop rate (0%). Headroom permitted 16 calls.
- **Key Limiting Factor:** Campaign concurrency headroom (capped at 25 concurrent).
```
