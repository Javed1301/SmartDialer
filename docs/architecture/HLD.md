# High-Level Design (HLD)
## SmartDialer — Concurrency-Safe Outbound Telephony System

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Author:** Software Architecture Team  
**Date:** 2026-11-24  

---

## 1. System Overview & Problem Statement

Collections agencies and customer outreach operations suffer from low agent productivity when using manual dialing. Agents spend upwards of 70% of their shift listening to ringback tones, voicemail, or disconnected numbers. 

Traditional solutions present a critical operational trade-off:
1. **Progressive Dialing (1:1 Ratio):** Completely safe and compliant (0% abandonment), but leaves agents idle during long ring cycles.
2. **Predictive Dialing (Statistical Overdialing):** Maximizes agent talk-time (>85%), but introduces the risk of **abandoned calls** (borrower answers when no agent is available), which is a serious regulatory and compliance violation.

### Core Architectural Objective:
To engineer a **SmartDialer** that maximizes agent utilization via statistical predictive pacing while guaranteeing **zero unassigned connected calls** through an authoritative, non-bypassable **Independent Safety Controller** and a concurrency-safe transactional core.

---

## 2. Functional & Non-Functional Requirements

### Functional Requirements:
- **FR-01:** Support both Progressive (1:1 agent-bound) and Predictive (statistical overdialing) modes.
- **FR-02:** Independent, non-bypassable Safety Controller that can `APPROVE`, `REDUCE`, `REJECT`, or force `PROGRESSIVE_FALLBACK`.
- **FR-03:** Concurrency-safe agent and borrower reservation across multiple concurrent workers.
- **FR-04:** Complete agent lifecycle tracking (`OFFLINE`, `AVAILABLE`, `RESERVED`, `DIALING`, `CONNECTED`, `WRAP_UP`, `PAUSED`).
- **FR-05:** Complete call lifecycle tracking (`QUEUED`, `RESERVED`, `INITIATED`, `RINGING`, `ANSWERED`, `CONNECTED`, `COMPLETED`, `FAILED`, `CANCELLED`).
- **FR-06:** Telecom provider abstraction supporting multiple provider profiles (Provider A: fast/reliable; Provider B: latent/flaky/OOO).
- **FR-07:** Idempotent, monotonic provider webhook event processing handling out-of-order and duplicate events.
- **FR-08:** Automated background recovery sweeps for worker crashes, expired leases, and orphaned records.
- **FR-09:** Supervisory agentic architecture for campaign monitoring, pacing analysis, and health tracking.
- **FR-10:** Discrete-event simulation runner for Scenarios A, B, C, and D.

### Non-Functional Requirements:
- **NFR-01 (Correctness):** Zero orphan connected calls. No call may transition to `CONNECTED` without an assigned eligible agent.
- **NFR-02 (Performance):** Sub-15ms allocation latency under 100 concurrent agents; support scaling to 1,000+ agents.
- **NFR-03 (Reliability):** Worker crashes or network timeouts must never leak locked agent or borrower resources.
- **NFR-04 (Observability):** Structured decision logs explaining every pacing recommendation and safety decision.
- **NFR-05 (Simplicity):** Modular monolith architecture runnable locally without distributed infrastructure overhead (Kafka/Redis).

---

## 3. High-Level Architecture Diagram

```mermaid
graph TD
    subgraph ClientAndUI [API & Client Layer]
        API[FastAPI Web Framework / REST API]
        SUP_UI[Supervisor Dashboard / Telemetry]
    end

    subgraph SupervisoryLayer [Agentic Supervisory Architecture - Advisory]
        CSA[Campaign Supervisor Agent]
        PAA[Pacing Analyst Agent]
        PHMA[Provider Health Monitoring Agent]
        RRA[Recovery & Reconciliation Agent]
        CSMA[Compliance & Safety Monitoring Agent]
    end

    subgraph DialingCore [Deterministic Core Execution Pipeline]
        CM[Campaign Manager]
        PDS[Progressive Dialer Engine<br/>1:1 Agent-Bound]
        PPE[Predictive Pacing Engine<br/>Statistical EWMA Pacing]
        ISC[INDEPENDENT SAFETY CONTROLLER<br/>Authoritative Deterministic Gate]
        TCA[Transactional Call Allocator<br/>Atomic Agent & Borrower Reservation]
    end

    subgraph Persistence [Database Layer - ACID]
        DB[(PostgreSQL / SQLite<br/>Row-Level Locks / Leases / Versioning)]
        OB[(Transactional Outbox Table)]
    end

    subgraph AsyncExecution [Asynchronous Worker & Dispatch Layer]
        ODS[Outbox Dispatcher Service]
        WS[Worker Scheduler / Heartbeat Daemon]
        RS[Recovery & Reconciliation Service]
    end

    subgraph ProviderLayer [Telecom Abstraction Layer]
        TPR[Telecom Provider Registry & Circuit Breaker]
        MPA[Mock Provider A<br/>Fast & Reliable]
        MPB[Mock Provider B<br/>Latent, Flaky, Duplicates, OOO]
    end

    subgraph IngestionLayer [Event Ingestion & Processing]
        EVP[Idempotent Event Processor<br/>Monotonic State Machine Guard]
    end

    %% Flows
    API --> CM
    CM --> PDS
    CM --> PPE
    PDS --> ISC
    PPE -.->|Advisory Proposal Only| ISC
    ISC -->|Authorized Quota| TCA
    TCA -->|Atomic Commit| DB
    TCA -->|Write Event| OB
    OB --> ODS
    ODS --> TPR
    TPR --> MPA
    TPR --> MPB
    MPA -.->|Webhooks| API
    MPB -.->|Webhooks| API
    API --> EVP
    EVP -->|Monotonic Update| DB

    %% Supervisory Flow
    DB -.->|Read State| SupervisoryLayer
    SupervisoryLayer -.->|Advisory Alerts & Parameters| CM

    %% Recovery
    WS --> RS
    RS -->|Reconcile Leases| DB
```

---

## 4. Component Responsibilities & Communication Boundaries

| Component | Responsibility | Allowed to Make External Network Calls? |
|---|---|:---:|
| **Campaign Manager** | Manages campaign state, concurrency limits, and orchestrates pacing runs. | **NO** |
| **Pacing Engine (Progressive/Predictive)** | Pure mathematical calculation of desired dial quantities based on EWMA. | **NO** (Advisory Only) |
| **Independent Safety Controller** | Authoritative gatekeeper. Evaluates proposal against live DB state and limits. | **NO** |
| **Call Allocator** | Executes atomic ACID transaction to pair borrower and agent and write to Outbox. | **NO** |
| **Transactional Outbox Table** | Decouples DB transaction from external network latency. | N/A (Storage) |
| **Outbox Dispatcher Service** | Reads pending outbox entries post-commit and dispatches to telecom provider. | **YES** (Only component) |
| **Telecom Provider Interface** | Abstracts carrier-specific SIP/HTTP protocols. Normalizes responses and errors. | **YES** |
| **Provider Event Processor** | Ingests webhooks, validates idempotency keys, and enforces monotonic state changes. | **NO** |
| **Recovery Service** | Periodic daemon sweeping expired worker leases and orphaned call records. | **YES** (Status queries) |
| **Supervisory AI Agents** | Out-of-band telemetry analysis, parameter recommendation, and anomaly detection. | **NO** (Advisory Only) |

---

## 5. End-to-End Data Flow

1. **Pacing Cycle Initiation:** A worker triggers a dial evaluation cycle for an active campaign.
2. **Pacing Proposal:** The `PredictivePacingEngine` inspects recent answer rates, call durations, and idle agents, proposing $N$ calls with an explainable reasoning string.
3. **Safety Authorization:** The `SafetyController` queries live database state (active agents, ringing calls, carrier circuit breaker). It clamps $N$ to an authorized limit $M \le N$, or commands a fallback.
4. **Atomic Reservation:** `CallAllocator` opens a short database transaction. It atomically reserves $M$ available agents and $M$ eligible borrowers (checking cooldowns), creates $M$ call records in `RESERVED` state, writes $M$ outbox records, and **commits immediately**.
5. **Telecom Dispatch:** The asynchronous `OutboxDispatcher` reads committed outbox records and sends SIP/HTTP requests to the Telecom Provider outside of any database transaction.
6. **Provider Callbacks:** Telecom provider posts webhooks (`RINGING`, `ANSWERED`, `COMPLETED`, `FAILED`).
7. **Idempotent Ingestion:** `ProviderEventProcessor` checks the `provider_event_id` unique index and validates against `CallStateMachine` ordinal ranks before applying state updates.
8. **Bridge & Compliance:** Upon `ANSWERED`, the system bridges the call to the reserved agent and transitions to `CONNECTED`. If the agent disconnected during ring time, the call is immediately cancelled (Zero-Orphan Invariant) and logged as a safety incident.
