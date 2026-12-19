# Requirement Traceability Matrix (RTM)
## SmartDialer — Technical Assignment Compliance & Traceability

**Assignment Document:** `Tech Assignment - Hiring 2026 (1).pdf` (10 Pages)  
**Status:** DRAFT — ARCHITECTURE PLANNING  
**Date:** 2026-11-24  

---

## 1. Traceability Matrix

| Req ID | Requirement Description | PDF Page | Proposed Architecture Component | Implementation Priority | Verification Method |
|:---:|---|:---:|---|:---:|---|
| **REQ-01** | **Progressive Dialing Mode:** 1 available agent $\to$ at most 1 outbound call. System must select borrower, allocate agent, manage reservation, and handle failures safely. | Page 1, 2 | `ProgressiveDialerService`, `CallAllocator` | P0 (Critical) | `ProgressiveDialerTest`: Verify that with N available agents, exactly $\le N$ calls are dispatched; assert 0 orphaned calls. |
| **REQ-02** | **Predictive Dialing Mode:** Statistical overdialing based on estimated answer rates, talk times, ringing times, and agent turnover. | Page 1, 2, 6 | `PredictivePacingEngine` (EWMA statistical model) | P0 (Critical) | `PredictiveEngineTest`: Verify proposal formula across Scenarios A, B, C, D with fluctuating answer rates (20% to 80%). |
| **REQ-03** | **Independent Safety Controller:** Mandatory authorization boundary between Pacing Engine and Call Allocator. Pacing engine cannot bypass or disable it. | Page 2 | `SafetyController` (Deterministic Gatekeeper) | P0 (Critical) | `SafetyControllerTest`: Feed reckless proposals (e.g. 500 calls with 2 agents); assert controller clamps/rejects/forces progressive fallback. |
| **REQ-04** | **Agent Lifecycle & FSM:** Explicit states: `OFFLINE`, `AVAILABLE`, `RESERVED`, `DIALING`, `CONNECTED`, `WRAP_UP`, `PAUSED`. Enforce transition guards and heartbeat timeout. | Page 3 | `AgentStateMachine`, `AgentService` | P0 (Critical) | `AgentStateMachineTest`: Verify all valid transitions; assert invalid transitions throw `IllegalStateTransitionException`. |
| **REQ-05** | **Call Lifecycle & FSM:** Explicit states: `QUEUED`, `RESERVED`, `INITIATED`, `RINGING`, `ANSWERED`, `CONNECTED`, `COMPLETED`, `FAILED`, `CANCELLED`. Strict distinction between `ANSWERED` and `CONNECTED`. | Page 3, 4 | `CallStateMachine`, `CallService` | P0 (Critical) | `CallStateMachineTest`: Verify monotonic rank progression; assert terminal state immutability. |
| **REQ-06** | **Concurrent Agent Allocation:** Multiple workers attempting to reserve the same agent simultaneously must not double-reserve. | Page 3, 5 | `ReservationService` (`SELECT ... FOR UPDATE SKIP LOCKED` / Atomic Conditional UPDATE) | P0 (Critical) | `AgentConcurrencyTest`: 20 concurrent threads attempt to reserve the same single `AVAILABLE` agent; assert exactly 1 succeeds. |
| **REQ-07** | **Concurrent Borrower Allocation:** Multiple workers attempting to reserve the same borrower lead simultaneously must not double-dial. | Page 5 | `BorrowerService`, `ReservationService` | P0 (Critical) | `BorrowerConcurrencyTest`: 20 concurrent threads compete for borrower leads; assert no lead is assigned to multiple workers. |
| **REQ-08** | **Duplicate Provider Events:** Telecom provider delivers duplicate webhooks (e.g., duplicate `ANSWERED`). Must be idempotent. | Page 3, 4, 6 | `ProviderEventProcessor`, `IdempotencyService` | P0 (Critical) | `IdempotencyTest`: Inject identical `provider_event_id` and payload 5 times; assert single state transition and HTTP 200 `DUPLICATE`. |
| **REQ-09** | **Out-of-Order Provider Events:** Provider delivers events out of order (e.g. `COMPLETED` before `ANSWERED`, or `RINGING` after `COMPLETED`). | Page 4, 6 | `CallStateMachine` (Ordinal `STATE_RANK` Monotonic Guard) | P0 (Critical) | `OutOfOrderEventTest`: Dispatch `COMPLETED` then `ANSWERED`; assert call remains `COMPLETED` and agent is not leaked. |
| **REQ-10** | **Worker Crash Recovery:** Worker crashes after reserving agent/borrower, or after initiating call. System must recover gracefully. | Page 4, 5 | `RecoveryService`, `WorkerHeartbeatManager` | P0 (Critical) | `WorkerCrashRecoveryTest`: Insert expired lease reservation; trigger recovery sweep; verify agent $\to$ `AVAILABLE`, borrower $\to$ `PENDING`. |
| **REQ-11** | **Provider Outage & Timeouts:** Carrier latency spikes or calls time out without callback. System must circuit-break and reconcile. | Page 4, 5, 6 | `ProviderCircuitBreaker`, `ProviderHealthMonitor` | P1 (High) | `ProviderOutageTest`: Inject 5 consecutive timeouts; assert breaker trips to `OPEN`, dialer switches to `PROGRESSIVE_FALLBACK`. |
| **REQ-12** | **Sudden Agent Availability Drop:** E.g., 100 available agents drop to 60 in seconds. System must react immediately. | Page 6 | `SafetyController` (Real-time DB query), `AgentService` | P0 (Critical) | `AgentDropTest`: Drop 40 agents mid-flight; assert predictive proposal is immediately rejected/reduced by Safety Controller. |
| **REQ-13** | **Telecom Provider Abstraction:** Provider-agnostic interface with at least 2 mock implementations (Provider A: fast/reliable; Provider B: latent/flaky/OOO). | Page 4 | `ITelecomProvider` ABC, `MockProviderA`, `MockProviderB` | P0 (Critical) | `ProviderContractTest`: Run test suite against both Provider A and Provider B; verify dialect normalization and error handling. |
| **REQ-14** | **Multi-Worker Distributed Execution:** Multiple dialer workers operating on the same campaign without collisions or duplicate jobs. | Page 4, 5 | `WorkerManager`, `AllocationKey` partitioning, `TransactionalOutbox` | P1 (High) | `MultiWorkerSimulationTest`: Run 3 concurrent worker processes against the same campaign; verify zero duplicate calls. |
| **REQ-15** | **Explainable Predictive Logic:** Why did the system make this many calls right now? System must produce structured decision records. | Page 6, 7 | `PacingDecisionRecord`, `PredictivePacingEngine` | P1 (High) | `PacingExplainabilityTest`: Inspect `PacingDecisionRecord` metadata; verify formula trace, inputs, and explainability reasoning string. |
| **REQ-16** | **Simulation Scenarios A, B, C, D:** Run simulator under defined answer rates and talk times, measuring utilization, abandonment, and safety decisions. | Page 6, 7 | `SimulationEngine` | P1 (High) | `SimulationRunner`: Execute Scenarios A (20%), B (50%), C (70%), D (Dynamic); generate comparative metrics report. |
| **REQ-17** | **Scalability Analysis (100 to 10,000 Agents):** Document bottleneck progression, database impact, worker model, and remediation strategy. | Page 7 | Architecture Documentation (`docs/architecture/HLD.md`, `LLD.md`) | P1 (High) | Load benchmark analysis, analytical queueing theory model (M/M/c), and empirical contention profiling. |
| **REQ-18** | **Zero-Orphan Compliance Invariant:** Connected call must NEVER exist without an assigned eligible agent. Abandoned answer must be logged as compliance incident. | Page 1, 3, 10 | `CallStateMachine`, `SafetyController` | P0 (Critical) | `ZeroOrphanInvariantTest`: Simulate sudden agent absence on answered call; assert immediate call cancellation, 0 orphan connections. |
| **REQ-19** | **Supervisory Agentic Architecture:** Bounded multi-agent supervisory intelligence for monitoring, health analysis, and anomaly explanation without bypassing deterministic safety. | Prompt Part 7 | `CampaignSupervisorAgent`, `PacingAnalystAgent`, `SafetyAuditAgent` | P2 (Medium) | Supervisory unit tests; verify agents operate strictly as advisors and cannot invoke telecom dispatch. |

---

## 2. Evaluation Criteria & Weight Mapping

| Evaluation Area | Weight | Covered By Components | Verification Documents |
|---|:---:|---|---|
| **System Design** | **20%** | Modular Monolith, Domain-Driven Design, Clean Interface Layering | `docs/architecture/HLD.md`, `LLD.md` |
| **Distributed Systems & Concurrency** | **15%** | Atomic Conditional Updates, `SELECT FOR UPDATE SKIP LOCKED`, Leases, Outbox Pattern | `docs/architecture/CONCURRENCY_AND_DISTRIBUTED_SYSTEMS.md` |
| **Progressive Dialing** | **10%** | `ProgressiveDialerService`, 1:1 Agent-Call Bound, Real-time agent reservation | `docs/architecture/LLD.md`, Unit Tests |
| **Predictive Pacing** | **15%** | `PredictivePacingEngine`, EWMA Answer Rate, Agent Turnover Model, Explainability | `docs/architecture/PREDICTIVE_PACING.md` |
| **Safety & Correctness** | **15%** | `SafetyController`, Non-Bypassable Authorization, Zero-Orphan Invariant | `docs/architecture/SAFETY_CONTROLLER.md` |
| **Failure Handling** | **10%** | `RecoveryService`, Circuit Breakers, OOO Monotonic Guards, Idempotency | `docs/architecture/FAILURE_HANDLING.md` |
| **Testing & Performance** | **10%** | Unit, Integration, Concurrency, and Scenarios A–D Simulation Harness | `docs/architecture/TESTING_AND_SIMULATION.md` |
| **Code Quality & Documentation** | **5%** | Type annotations, ADRs, Traceability Matrix, Clean Scaffolding | `docs/architecture/ARCHITECTURE_DECISIONS.md`, Project Structure |
