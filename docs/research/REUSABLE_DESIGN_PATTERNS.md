# Reusable Design Patterns
## SmartDialer — Extracted Engineering Patterns from Reference Implementations

**Status:** Research Complete  
**Based on:** Verified code inspection of Inayath-MD (Java/Spring), 2303A52440 (Python/stdlib), OpenDialer (Node.js/SQLite)  
**Repositories Inaccessible:** Kushmeshand, kshivakiran, JenishAllu (private/deleted — not analysed)

---

## Pattern 1: Atomic Agent Reservation

### Best Implementation
**Repository:** Inayath-MD/smartdialer (database-level) + 2303A52440/smartdialer (in-memory CAS)

### Where Implemented
- Inayath-MD: `AgentRepository.java` — custom `@Modifying @Query`; `AgentStateMachine.java`
- 2303A52440: `agent_state_machine.py` — `try_reserve_agent()` with `threading.RLock` + `version`

### The Pattern (Database Level)
```sql
UPDATE agents
SET status = 'RESERVED',
    current_call_id = :callId,
    version = version + 1
WHERE id = :agentId
  AND status = 'AVAILABLE';
-- affected_rows = 1 → reservation succeeded
-- affected_rows = 0 → another worker got there first; back off immediately
```

### The Pattern (In-Memory Level — Python)
```python
def try_reserve_agent(self, agent_id: str, expected_version: int) -> bool:
    with self._lock:  # threading.RLock
        agent = self._agents[agent_id]
        if agent.status != AgentStatus.AVAILABLE:
            return False
        if agent.version != expected_version:
            return False  # CAS version mismatch
        agent.status = AgentStatus.RESERVED
        agent.version += 1
        agent.lease_expiry = time.time() + LEASE_TTL_SECONDS
        return True
```

### Why Useful
The database-level conditional UPDATE is the definitive solution for multi-worker distributed systems. It delegates the serialisation problem to the database's row-level locking mechanism — the simplest and most reliable approach. The in-memory CAS is appropriate for single-process prototypes.

### Recommendation: **ADOPT (database level for production; in-memory CAS for prototype)**
- For Python/FastAPI + SQLite: Use `UPDATE agents SET status='RESERVED' WHERE id=? AND status='AVAILABLE'` and check `cursor.rowcount == 1`
- At scale: Upgrade to PostgreSQL with `SELECT FOR UPDATE SKIP LOCKED` for batch allocation

---

## Pattern 2: Atomic Borrower Reservation

### Best Implementation
**Repository:** Inayath-MD/smartdialer

### Where Implemented
`BorrowerRepository.java` — same conditional UPDATE pattern applied to borrowers

### The Pattern
```sql
UPDATE borrowers
SET status = 'RESERVED',
    version = version + 1
WHERE id = :borrowerId
  AND status = 'PENDING'
  AND (cooldown_until IS NULL OR cooldown_until < NOW())
  AND attempt_count < :maxAttempts;
```

### Additional Design: Cooldown
- Failed/unanswered calls set `cooldown_until = NOW() + exponential_backoff`
- Recovery releases borrower back to PENDING after crash
- Attempt count enforced to prevent repeated nuisance calls

### Recommendation: **ADOPT**

---

## Pattern 3: Concurrency Control Mechanism

### Best Implementation
**Repository:** Inayath-MD (database-level atomic updates) confirmed by 2303A52440 (CAS + version)

### Chosen Mechanism: Database-Level Conditional UPDATE + Optimistic Locking

**Why not pessimistic locking (`SELECT FOR UPDATE`):**
- Holds row locks for the duration of the transaction
- If the transaction includes external calls (slow provider HTTP), other workers starve
- Not needed when the Transactional Outbox pattern is used (external calls happen post-commit)

**Why not application-level locks (mutexes/semaphores):**
- Not safe across multiple processes or workers
- Break completely in distributed deployment

**The correct hierarchy:**
1. `UPDATE ... WHERE status='AVAILABLE'` as the atomic gate (primary)
2. `@Version` / `version` field as optimistic lock guard against concurrent updates
3. `threading.RLock` as thread-safety guard within a single process (prototype only)
4. `SELECT FOR UPDATE SKIP LOCKED` for batch queries at scale (PostgreSQL)

### Recommendation: **ADOPT with layered approach**

---

## Pattern 4: State Machine Design

### Best Implementation
**Repository:** 2303A52440 (call state machine) + Inayath-MD (both state machines)

### The Pattern — Agent State Machine
```python
VALID_TRANSITIONS: Dict[AgentStatus, Set[AgentStatus]] = {
    AgentStatus.OFFLINE:    {AgentStatus.AVAILABLE},
    AgentStatus.AVAILABLE:  {AgentStatus.RESERVED, AgentStatus.PAUSED, AgentStatus.OFFLINE},
    AgentStatus.RESERVED:   {AgentStatus.DIALING, AgentStatus.AVAILABLE, AgentStatus.OFFLINE},
    AgentStatus.DIALING:    {AgentStatus.CONNECTED, AgentStatus.AVAILABLE, AgentStatus.OFFLINE},
    AgentStatus.CONNECTED:  {AgentStatus.WRAP_UP, AgentStatus.OFFLINE},
    AgentStatus.WRAP_UP:    {AgentStatus.AVAILABLE, AgentStatus.PAUSED, AgentStatus.OFFLINE},
    AgentStatus.PAUSED:     {AgentStatus.AVAILABLE, AgentStatus.OFFLINE},
}
```

### The Pattern — Call State Machine with OOO Protection (from 2303A52440)
```python
STATE_RANK: Dict[CallStatus, int] = {
    CallStatus.QUEUED:     0,
    CallStatus.RESERVED:   1,
    CallStatus.INITIATED:  2,
    CallStatus.RINGING:    3,
    CallStatus.ANSWERED:   4,
    CallStatus.CONNECTED:  5,
    CallStatus.COMPLETED:  6,
    CallStatus.FAILED:     6,
    CallStatus.CANCELLED:  6,
}

TERMINAL_STATES = {CallStatus.COMPLETED, CallStatus.FAILED, CallStatus.CANCELLED}

def process_provider_event(self, event_id: str, target_status: CallStatus):
    # 1. Idempotency check
    if event_id in self._processed_events:
        return  # Duplicate — silently ignore
    # 2. Terminal state lock
    if self.current_status in TERMINAL_STATES:
        return  # Cannot leave terminal state
    # 3. Backward rank rejection (out-of-order protection)
    if STATE_RANK[target_status] < STATE_RANK[self.current_status]:
        return  # Late/out-of-order event — ignore
    # 4. Apply transition
    self._processed_events.add(event_id)
    self.current_status = target_status
```

### The Critical ANSWERED vs CONNECTED Distinction (from Inayath-MD)
- **ANSWERED**: Borrower picked up — audio live on borrower side, agent bridge NOT yet confirmed
- **CONNECTED**: Audio bridge confirmed between borrower AND an eligible agent
- If ANSWERED arrives with no eligible agent → immediately transition to CANCELLED (zero-orphan invariant)

### Recommendation: **ADOPT both patterns**

---

## Pattern 5: Predictive Pacing Algorithm

### Best Implementation
**Repository:** Inayath-MD (complete EWMA formula) + 2303A52440 (rolling window implementation)

### The Algorithm (synthesised from both)

**Step 1 — EWMA Answer Rate Update (after each call outcome)**
```python
alpha = 0.3  # EWMA smoothing factor
ewma_answer_rate = alpha * observed_answer + (1 - alpha) * ewma_answer_rate
ewma_talk_time = alpha * actual_talk_time + (1 - alpha) * ewma_talk_time
```

**Step 2 — Estimate Agent Turnover During Ring Time**
```python
T_ring = 25  # seconds (average ring + call setup latency)
expected_freed = connected_agents * (T_ring / ewma_talk_time) * 0.75
# 25% haircut applied — guard against long-tail call durations
```

**Step 3 — Net Available Capacity**
```python
pending_answers = ringing_calls * ewma_answer_rate
net_capacity = max(0, available_agents + expected_freed - pending_answers)
```

**Step 4 — Raw Proposal**
```python
raw_proposed = net_capacity / ewma_answer_rate  # if answer_rate > 0
```

**Step 5 — Apply Safety Multipliers**
```python
S_margin = 0.85           # 15% conservative buffer
F_latency = latency_factor(provider_latency_ms)  # 0.50–1.00
F_abandon = 0.90 if campaign_target_abandon <= 0.03 else 1.0
C_confidence = confidence_factor(historical_call_count)  # 0.65–0.98

recommended = floor(raw_proposed * S_margin * F_latency * F_abandon * C_confidence)
```

**Step 6 — Apply Hard Limits**
```python
# Campaign concurrency ceiling
recommended = min(recommended, max_concurrent - (ringing + connected))
# Provider outage cutoff
if provider_failure_rate > 0.25:
    recommended = 0
# Min/max safety bounds
recommended = max(0, min(recommended, available_agents * 2))  # Never exceed 2x overdial
```

**Step 7 — Generate Explainable Reasoning Record**
```python
reasoning = f"Paced {recommended} calls (Raw:{raw_proposed:.1f}, NetCap:{net_capacity:.1f}, AnsRate:{ewma_answer_rate*100:.1f}%, Conf:{C_confidence:.2f}, LatFactor:{F_latency:.2f}, Headroom:{headroom})"
```

### Recommendation: **ADOPT this exact algorithm**
- Clear inputs, deterministic output, explainable reasoning
- Advisory only — no authority to initiate calls
- Adapts via EWMA as campaign conditions change

---

## Pattern 6: Independent Safety Controller

### Best Implementation
**Repository:** 2303A52440 (cleanest interface contract) + Inayath-MD (most complete implementation)

### The Pattern

```python
@dataclass
class SafetyDecision:
    action: Literal['APPROVE', 'REDUCE', 'REJECT', 'PROGRESSIVE_FALLBACK']
    approved_calls: int
    reason: str
    effective_mode: DialingMode

class SafetyController:
    """
    Independent, authoritative authorization gate.
    Has READ access to current state.
    Has NO authority to initiate calls or modify state.
    """
    
    def evaluate(self, proposed_calls: int, campaign: Campaign, 
                 live_state: LiveDialerState) -> SafetyDecision:
        
        # Check 1: Sudden agent drop emergency
        if live_state.agent_drop_rate_15s >= 0.30:
            return SafetyDecision('REJECT', 0, 'Emergency: 30%+ agent drop in 15s', DialingMode.PROGRESSIVE)
        
        # Check 2: Provider circuit breaker
        if live_state.provider_failure_rate > 0.15:
            return SafetyDecision('PROGRESSIVE_FALLBACK', 
                                   live_state.available_agents, 
                                   'Provider failure rate > 15%', DialingMode.PROGRESSIVE)
        
        # Check 3: Abandon rate protection
        if live_state.recent_abandon_rate > 0.03 and live_state.recent_calls >= 10:
            return SafetyDecision('PROGRESSIVE_FALLBACK', 
                                   live_state.available_agents, 
                                   'Abandon rate > 3%', DialingMode.PROGRESSIVE)
        
        # Check 4: Campaign concurrency ceiling
        headroom = campaign.max_concurrent - live_state.active_calls
        approved = min(proposed_calls, headroom, live_state.available_agents * 2)
        
        if approved <= 0:
            return SafetyDecision('REJECT', 0, 'No headroom or agents', DialingMode.PROGRESSIVE)
        elif approved < proposed_calls:
            return SafetyDecision('REDUCE', approved, f'Reduced {proposed_calls}→{approved}: capacity limit', campaign.mode)
        else:
            return SafetyDecision('APPROVE', approved, 'All checks passed', campaign.mode)
```

### Architectural Invariant
The Safety Controller:
- Has **read-only** access to system state
- Has **no dependency** on the pacing engine or telecom provider
- Is **called by** the Call Allocator (not by the pacing engine)
- Cannot be bypassed — the Call Allocator always calls it before allocation

### Recommendation: **ADOPT this exact interface contract**

---

## Pattern 7: Event Processing — Idempotency + Out-of-Order Protection

### Best Implementation
**Repository:** 2303A52440 (`call_state_machine.py`) — most elegant; Inayath-MD (`ProviderEventRecord.java`) — most complete for distributed systems

### For In-Memory Prototype (Python)
```python
# Deduplication via event ID set
_processed_events: Set[str] = set()

# OOO protection via ordinal ranking
STATE_RANK: Dict[CallStatus, int] = { ... }

def process_event(self, event_id: str, event_type: ProviderEventType):
    if event_id in self._processed_events:
        return ProcessingResult.DUPLICATE
    if self.status in TERMINAL_STATES:
        return ProcessingResult.STALE_TERMINAL
    if STATE_RANK[target] < STATE_RANK[self.status]:
        return ProcessingResult.OUT_OF_ORDER
    self._processed_events.add(event_id)
    self.status = target
    return ProcessingResult.APPLIED
```

### For Database-Backed System
```sql
-- Unique constraint prevents duplicate inserts
CREATE UNIQUE INDEX idx_provider_event_id ON provider_events(provider_event_id);

-- Conditional UPDATE prevents backward transitions
UPDATE calls 
SET status = :target_status
WHERE id = :call_id
  AND status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')
  AND status_rank < :target_rank;
```

### Recommendation: **ADOPT both patterns combined**

---

## Pattern 8: Worker Recovery / Crash Recovery

### Best Implementation
**Repository:** 2303A52440 (`recovery.py`) for pattern; Inayath-MD (`RecoveryService.java`) for production implementation

### The Dual-Pass Sweep Pattern
```python
def run_cleanup_sweep():
    # Pass 1: Stale agent leases
    for agent in get_agents_in_state(AgentStatus.RESERVED):
        if agent.lease_expiry < now() or (now() - agent.reserved_at) > TIMEOUT_SECONDS:
            agent.status = AgentStatus.AVAILABLE
            agent.current_call_id = None
    
    # Pass 2: Orphaned calls
    for call in get_calls_in_state([CallStatus.RESERVED, CallStatus.INITIATED]):
        if call.initiated_at is None and (now() - call.created_at) > 30:
            call.status = CallStatus.CANCELLED
            release_agent(call.agent_id)
            release_borrower(call.borrower_id)
        elif call.initiated_at and (now() - call.initiated_at) > 60:
            outcome = query_provider(call.provider_call_id)
            if outcome == UNKNOWN:
                call.status = CallStatus.FAILED  # Safe: never retry unknown outcome
                call.failure_reason = 'RECOVERY_NO_PROVIDER_CONFIRMATION'
```

### Critical Rule
> **Never blindly retry an external call when its previous outcome is unknown.**
> An in-flight call that produced an unknown outcome must be marked FAILED — not retried — to prevent duplicate calls to the borrower.

### Recommendation: **ADOPT this sweep pattern**

---

## Pattern 9: Telecom Provider Abstraction

### Best Implementation
**Repository:** 2303A52440 (`telecom/base.py`) — cleanest ABC; Inayath-MD (`TelecomProvider.java`) — most complete

### The Pattern
```python
from abc import ABC, abstractmethod
from typing import Callable

class TelecomProvider(ABC):
    
    @abstractmethod
    def get_provider_id(self) -> str:
        """Return unique identifier for this provider."""
        pass
    
    @abstractmethod
    def set_event_callback(self, callback: Callable[[ProviderEvent], None]) -> None:
        """Register callback for receiving asynchronous call events."""
        pass
    
    @abstractmethod
    def place_call(self, call_request: CallRequest) -> CallResponse:
        """
        Initiate an outbound call. Returns immediately with provider_call_id.
        Events (RINGING, ANSWERED, COMPLETED, FAILED) arrive via callback.
        """
        pass
    
    @abstractmethod
    def cancel_call(self, provider_call_id: str) -> None:
        """Cancel a previously placed call."""
        pass
    
    @abstractmethod
    def query_call_status(self, provider_call_id: str) -> CallStatus:
        """Query current status (used during recovery when callback was missed)."""
        pass
    
    @abstractmethod
    def get_provider_status(self) -> ProviderStatus:
        """Return health metrics: failure_rate, latency_ms, operational flag."""
        pass
```

### Mock Provider Differentiation
```python
class MockProviderA(TelecomProvider):
    """Fast, reliable. Low latency (10–50ms). <1% failure rate. No duplicates."""
    
class MockProviderB(TelecomProvider):
    """
    Realistic failure simulation:
    - Latency: 500–2000ms (occasionally timeout)
    - Failure rate: ~15%
    - Duplicates: 20% chance of sending event twice
    - OOO: 10% chance of sending RINGING after ANSWERED
    """
```

### Recommendation: **ADOPT this exact ABC pattern**

---

## Pattern 10: Testing Approach

### Best Implementation
**Repository:** Inayath-MD (most comprehensive) + 2303A52440 (most focused)

### Essential Test Categories (from verified code)

**1. Concurrency Tests** (from Inayath-MD, 2303A52440)
```python
def test_two_workers_cannot_reserve_same_agent():
    """20 concurrent threads all attempt to reserve the same AVAILABLE agent.
    Assert: exactly 1 succeeds, 19 get rejected."""
    agent = create_available_agent()
    results = run_concurrent(lambda: try_reserve_agent(agent.id), n=20)
    assert sum(r.success for r in results) == 1
```

**2. Idempotency Tests** (from Inayath-MD, 2303A52440)
```python
def test_duplicate_answered_events_are_idempotent():
    call = create_call_in_state(CallStatus.RINGING)
    process_event(call, event_id="evt-1", type=EventType.ANSWERED)
    process_event(call, event_id="evt-1", type=EventType.ANSWERED)  # Duplicate
    assert call.status == CallStatus.ANSWERED  # No duplicate state transition
```

**3. Out-of-Order Tests** (from Inayath-MD, 2303A52440)
```python
def test_completed_followed_by_answered_does_not_regress():
    call = create_call_in_state(CallStatus.COMPLETED)
    process_event(call, event_id="evt-late", type=EventType.ANSWERED)
    assert call.status == CallStatus.COMPLETED  # Terminal state preserved
```

**4. Safety Bypass Tests** (from Inayath-MD, 2303A52440)
```python
def test_predictive_engine_cannot_bypass_safety_controller():
    """Even if pacing engine proposes 1000 calls with 5 available agents,
    Safety Controller must cap to safe limit."""
    recommendation = pacing_engine.propose(campaign, state_with_5_agents)
    safety_result = safety_controller.evaluate(1000, campaign, state_with_5_agents)
    assert safety_result.approved_calls <= 5
```

**5. Recovery Tests** (from both repos)
```python
def test_stale_reservations_recovered_safely():
    agent = reserve_agent()
    simulate_worker_crash()  # No explicit release
    time.sleep(TIMEOUT + 1)
    recovery_service.run_sweep()
    assert agent.status == AgentStatus.AVAILABLE  # Released by recovery
```

**6. Simulation Tests** (from Inayath-MD)
- Scenario A: 20% answer rate, 120s talk time
- Scenario B: 50% answer rate, 90s talk time
- Scenario C: 70% answer rate, 180s talk time
- Scenario D: Dynamic changing answer rate

### Recommendation: **ADOPT this full test taxonomy**

---

## Summary: Recommended Adoption Decisions

| Pattern | Source | Recommendation | Notes |
|---|---|---|---|
| Atomic Agent Reservation | Inayath-MD + 2303A52440 | **ADOPT** | Use DB conditional UPDATE for production |
| Atomic Borrower Reservation | Inayath-MD | **ADOPT** | Same SQL pattern + cooldown logic |
| Concurrency Control | Inayath-MD (DB-level) | **ADOPT** | Conditional UPDATE is simplest and safest |
| Agent State Machine | 2303A52440 | **ADOPT** | VALID_TRANSITIONS dict + RLock → upgrade to DB for production |
| Call State Machine | 2303A52440 | **ADOPT** | STATE_RANK + _processed_events is elegant and testable |
| ANSWERED vs CONNECTED distinction | Inayath-MD | **ADOPT** | Critical compliance invariant |
| Predictive Pacing Algorithm | Inayath-MD (formula) + 2303A52440 (impl) | **ADOPT** | EWMA-based, explainable, advisory-only |
| Safety Controller | 2303A52440 (interface) + Inayath-MD (impl) | **ADOPT** | 4-check sequential, independent, non-bypassable |
| Idempotency + OOO | 2303A52440 | **ADOPT** | STATE_RANK + event_id dedup |
| Transactional Outbox | Inayath-MD | **ADOPT** | Critical for database integrity under provider latency |
| Worker Recovery Sweep | Both | **ADOPT** | Dual-pass: agents then calls |
| Provider ABC | 2303A52440 | **ADOPT** | Clean interface; easy to swap providers |
| Mock Provider B (flaky) | 2303A52440 | **ADOPT** | Duplicates + OOO + latency simulation |
| Pre-dial compliance gate | OpenDialer | **ADOPT** | DNC + timezone check as pre-flight |
| Lead lifecycle management | OpenDialer + Inayath-MD | **ADOPT** | PENDING → RESERVED → COOLDOWN with attempt counting |
| Test taxonomy | Inayath-MD | **ADOPT** | 6 categories: concurrency, idempotency, OOO, safety bypass, recovery, simulation |

### What to AVOID
- **Blindly copying any single implementation** — each has gaps
- **Inayath-MD's Java/Spring Boot stack** — not suitable if Python is chosen
- **2303A52440's in-memory-only approach** — no persistence means crashes lose all state
- **OpenDialer's Node.js/SIP.js approach** — not aligned with the assignment's distributed systems focus
- **Any approach that holds a DB transaction open during external HTTP calls** — the Transactional Outbox pattern solves this
- **In-process mutexes (threading.RLock) for multi-worker deployments** — only safe within a single process
- **Adding Kafka/Redis/microservices prematurely** — the assignment explicitly warns against this

---

## Research Conclusion

The two most valuable reference repositories are:

1. **Inayath-MD** — provides the most complete production-ready architecture, particularly: Transactional Outbox pattern, full EWMA pacing formula with worked examples, comprehensive test suite with concurrent tests, scalability analysis, and the final architectural answer (7 pillars).

2. **2303A52440** — provides the clearest Python implementation patterns: STATE_RANK call state machine, CAS version-based agent reservation, 4-check safety controller interface, provider ABC, dual-pass recovery sweep, and rolling-window predictive pacing formula. This is the best reference for the Python implementation we will build.

**OpenDialer** provides two valuable patterns: pre-dial compliance gate and lead lifecycle management.

The 3 inaccessible repositories (Kushmeshand, kshivakiran, JenishAllu) contribute no verifiable findings and have been recorded as UNKNOWN throughout.
