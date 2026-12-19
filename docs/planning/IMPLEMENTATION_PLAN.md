# Implementation Plan (Milestones & Phased Execution)
## SmartDialer Prototype — Architecture & Engineering Roadmap

**Document Status:** READY FOR USER APPROVAL  
**Author:** Software Architecture Team  
**Date:** 2026-11-24  

---

> [!IMPORTANT]
> **CRITICAL APPROVAL GATE**  
> This implementation plan is currently in **READY FOR USER APPROVAL** status. Per system instructions, **NO BUSINESS LOGIC HAS BEEN IMPLEMENTED**. Execution of Milestone 1 and beyond will commence strictly after explicit review and approval by the user.

---

## 1. Phased Implementation Roadmap

```mermaid
gantt
    title SmartDialer Prototype Implementation Milestones
    dateFormat  X
    axisFormat %s

    section Phase 1 (Completed)
    Requirement Analysis & Traceability      :done, m0, 0, 1
    Local Repository Research & Comparison   :done, m1, 1, 2
    HLD, LLD, Concurrency & ADRs             :done, m2, 2, 3
    Project Scaffolding & Config             :done, m3, 3, 4

    section Phase 2 (Pending Approval)
    Milestone 1: Domain Models & FSMs        :active, m4, 4, 6
    Milestone 2: Concurrency & Allocation    :m5, 6, 8
    Milestone 3: Outbox & Telecom Providers  :m6, 8, 10
    Milestone 4: Pacing Engine & Safety Gate :m7, 10, 12
    Milestone 5: Event Ingestion & Recovery  :m8, 12, 14
    Milestone 6: Supervisory Agentic Layer   :m9, 14, 16
    Milestone 7: Simulation Scenarios A-D    :m10, 16, 18
    Milestone 8: Verification & Interview Prep:m11, 18, 20
```

---

## 2. Milestone Breakdown & Deliverables

### Milestone 1: Domain Entities & Finite State Machines
- **Deliverables:**
  - `src/smartdialer/domain/models/`: SQLAlchemy 2.0 models (`Campaign`, `Agent`, `Borrower`, `CallRecord`, `OutboxEvent`, `ProviderEventRecord`, `SafetyDecisionRecord`).
  - `src/smartdialer/domain/state_machines/`: `AgentStateMachine` and `CallStateMachine` (with ordinal `STATE_RANK` and terminal state immutability).
- **Verification:** Unit tests verifying valid/invalid transitions and terminal absorbing states.

### Milestone 2: Concurrency, Leases & Atomic Call Allocation
- **Deliverables:**
  - `src/smartdialer/infrastructure/persistence/`: Database session factory (SQLite WAL / PostgreSQL).
  - `src/smartdialer/application/allocation/`: `CallAllocator` with atomic conditional reservations (`UPDATE ... WHERE status='AVAILABLE'`) and time-bounded leases (`reserved_until`).
- **Verification:** Multithreaded concurrency test with 20 parallel threads competing for the same agent.

### Milestone 3: Transactional Outbox & Telecom Provider Abstraction
- **Deliverables:**
  - `src/smartdialer/infrastructure/providers/`: `ITelecomProvider` ABC, `MockProviderA` (fast/reliable), `MockProviderB` (latent/flaky/OOO), and `TelecomProviderRegistry`.
  - `src/smartdialer/infrastructure/workers/`: `OutboxDispatcherService` (asynchronous post-commit dispatch).
  - `src/smartdialer/infrastructure/recovery/`: `ProviderCircuitBreaker` (sliding-window failure tracking).
- **Verification:** Verify that slow or timing-out HTTP calls never hold open a database connection.

### Milestone 4: Predictive Pacing Engine & Independent Safety Controller
- **Deliverables:**
  - `src/smartdialer/application/pacing/`: `PredictivePacingEngine` implementing the full EWMA turnover formula and structured `PacingDecisionRecord`.
  - `src/smartdialer/application/safety/`: `SafetyController` implementing the 4-check non-bypassable authorization gate (`APPROVE`, `REDUCE`, `REJECT`, `PROGRESSIVE_FALLBACK`).
- **Verification:** Unit tests proving reckless proposals are clamped, provider outages trigger fallback, and agent drops halt dialing.

### Milestone 5: Webhook Event Ingestion, Idempotency & Crash Recovery
- **Deliverables:**
  - `src/smartdialer/api/routers/`: FastAPI endpoints for campaigns, agents, borrowers, dialer runs, and carrier webhooks (`POST /api/providers/{name}/events`).
  - `src/smartdialer/infrastructure/events/`: `ProviderEventProcessor` with unique index deduplication and monotonic rank filtering.
  - `src/smartdialer/infrastructure/recovery/`: `RecoveryService` background daemon sweeping stale leases and orphan calls.
- **Verification:** Inject duplicate webhooks, out-of-order `COMPLETED` before `ANSWERED`, and simulated worker crashes.

### Milestone 6: Bounded Supervisory Agentic Architecture
- **Deliverables:**
  - `src/smartdialer/agentic/`: `CampaignSupervisorAgent`, `PacingAnalystAgent`, `ProviderHealthAgent`, `ReconciliationAgent`, `SafetyAuditAgent`.
  - Structured operational explainability generators and anomaly alert sinks.
- **Verification:** Unit tests confirming supervisory agents can inspect telemetry but cannot invoke telecom dispatch.

### Milestone 7: Discrete-Event Simulation & Load Benchmarks
- **Deliverables:**
  - `src/smartdialer/simulation/`: `SimulationEngine` executing Scenarios A (20% answer, 120s talk), B (50%, 90s), C (70%, 180s), and D (Dynamic 20% to 80%).
  - Telemetry collector measuring agent utilization, abandonment rate, and zero-orphan compliance.
- **Verification:** Automated verification confirming 0 orphan calls across all simulation runs.

### Milestone 8: Documentation Finalization & Interview Defense
- **Deliverables:**
  - Finalized README with quickstart commands (`uvicorn smartdialer.main:app`).
  - OpenAPI Swagger documentation at `/docs`.
  - Technical interview defense guide answering all 10 discussion questions from the PDF.
