# Bounded Supervisory Agent Architecture

**SmartDialer Prototype — Milestone 6 Architecture Specification**  
**Role:** Principal AI Systems Architect & Distributed Systems Engineer  
**Status:** FULLY IMPLEMENTED & VERIFIED  

---

## 1. Executive Architectural Principle

> [!IMPORTANT]
> **Advisory & Observational Invariant**  
> Supervisory agents are strictly advisory and observational. They possess **zero operational authority** over the dialing system.

Supervisory agents inspect immutable telemetry snapshots, identify operational anomalies, explain automated mathematical decisions, generate transparent recommendations, and persist idempotent alerts for human operational review.

Supervisory agents are architecturally and programmatically barred from:
- Allocating agents or modifying agent occupancy.
- Reserving borrowers or altering borrower status.
- Creating call records or updating call lifecycle states.
- Dispatching requests to telecom carriers.
- Changing `SafetyController` decisions or overriding circuit breakers.
- Releasing quarantined resources (`AGENT_OCCUPANCY_UNKNOWN`, `UNDER_RECONCILIATION`).
- Mutating pacing parameters or modifying production configurations.
- Executing arbitrary database writes or executing recommendation steps automatically.

---

## 2. System Architecture & Component Interaction

The diagram below illustrates the strict separation of concerns. Operational components handle real-time concurrency, state transitions, and carrier interactions. The read-only telemetry boundary prevents any command from flowing from the supervisory layer back into the operational dialing path.

```mermaid
flowchart TD
    subgraph OperationalDialingPath["Operational Dialing Path (Milestones 1-5)"]
        direction TB
        PPE["PredictivePacingEngine<br/>(EWMA Turnover Formula)"] -->|Proposed Batch| SC["SafetyController<br/>(Non-Bypassable 4-Check Gate)"]
        SC -->|Authorized Batch| CA["CallAllocator<br/>(Atomic Agent & Borrower Lease CAS)"]
        CA -->|Atomic Commit| DB[("SQLAlchemy / Live DB<br/>PostgreSQL 16 / SQLite WAL")]
        CA -->|Outbox Event| OD["OutboxDispatcherService<br/>(Background Post-Commit Worker)"]
        OD -->|Initiate / Cancel| TP["ITelecomProvider<br/>(MockProviderA / MockProviderB)"]
        TP -->|Carrier Webhooks| PEP["ProviderEventProcessor<br/>(Monotonic FSM Ingestion)"]
        PEP -->|Transition Calls & Agents| DB
        RS["RecoveryService<br/>(Atomic CAS Fencing Sweeper)"] -->|Reclaim Stale Leases| DB
    end

    subgraph TelemetryBoundary["Read-Only Telemetry Boundary"]
        ROTS["ReadOnlyTelemetryService<br/>(SELECT Only, PII Masked, Bounded Snapshots)"]
        DB -.->|Read Committed Data| ROTS
        TP -.->|Read Health Metrics| ROTS
    end

    subgraph SupervisoryLayer["Bounded Supervisory Agentic Layer (Milestone 6)"]
        direction TB
        SO["SupervisoryOrchestrator<br/>(Failure-Isolated Parallel Runner)"]
        ROTS -->|Immutable TelemetrySnapshot| SO

        SO --> A1["CampaignSupervisorAgent"]
        SO --> A2["PacingAnalystAgent"]
        SO --> A3["ProviderHealthAgent"]
        SO --> A4["ReconciliationAgent"]
        SO --> A5["SafetyAuditAgent"]

        subgraph ExplainabilitySinks["Explainability & Alerting"]
            EXP["Explainability Engines<br/>(Pacing, Safety, Provider, Recon Explainer)"]
            AD["AnomalyDetector<br/>(10 Canonical Anomaly Types)"]
            AS[("Alert Sink<br/>(Idempotent InMemory / PostgreSQL DatabaseAlertSink)")]
        end

        A1 & A2 & A3 & A4 & A5 --> EXP
        A1 & A2 & A3 & A4 & A5 --> AD
        AD -->|Idempotent Alerts| AS
    end

    subgraph ExternalConsumers["External Human Oversight & Operations"]
        API["FastAPI Read-Only Supervision API<br/>(/api/supervision/*)"]
        SO -->|Consolidated Report| API
        AS -->|Active Alerts| API
        OPS["Human Operations Dashboard / Site Reliability Engineer"]
        API -->|Read-Only Insights| OPS
    end

    %% STRICT NON-BYPASSABILITY ENFORCEMENT ARROW
    SupervisoryLayer -.->|CANNOT SEND COMMANDS / NO WRITE PERMISSION| OperationalDialingPath
    style SupervisoryLayer fill:#f4f7fb,stroke:#2b5797,stroke-width:2px;
    style OperationalDialingPath fill:#fefaf6,stroke:#c45a00,stroke-width:2px;
    style TelemetryBoundary fill:#f0fff0,stroke:#2e8b57,stroke-width:2px;
```

---

## 3. The Five Supervisory Agents

Each agent implements the abstract interface `ISupervisoryAgent`:
```python
class ISupervisoryAgent(ABC):
    @property
    @abstractmethod
    def agent_name(self) -> str: ...

    @abstractmethod
    async def evaluate(self, telemetry: TelemetrySnapshot, correlation_id: str) -> SupervisoryResult: ...
```

| Agent Name | Core Responsibility | Input Snapshot Elements | Output Findings & Advisories |
| :--- | :--- | :--- | :--- |
| **`CampaignSupervisorAgent`** | Monitors campaign lifecycle health, queue growth, capacity utilization, and stalled throughput. | Campaign state, agent counts, call lifecycle counts. | Detects active campaigns with 0 eligible agents, stalled throughput, high call failure rates, and pending queues on paused campaigns. |
| **`PacingAnalystAgent`** | Explains predictive pacing proposals and detects anomalous pacing patterns without calculating batches. | Pacing telemetry, calculation breakdown, Safety decisions. | Explains clamped proposals, detects repeated zero-call proposals, flags sudden answer-rate shifts and low-confidence telemetry. |
| **`ProviderHealthAgent`** | Supervises telecom carrier latency, submission errors, timeouts, and webhook ingestion backlogs. | Provider latency, error rate, circuit breaker state, event processing queues. | Detects circuit OPEN states, latency spikes, carrier error spikes, submission uncertainty, and webhook processing backlogs. |
| **`ReconciliationAgent`** | Supervises unresolved calls, escalated webhooks, and quarantined agent/borrower workloads. | Unresolved call cases, quarantined agents, borrowers under reconciliation. | Prioritizes contradictory webhooks, detects old unresolved records (>300s), flags premature agent release anomalies. |
| **`SafetyAuditAgent`** | Independently audits runtime safety invariant compliance and downstream dispatch respect. | SafetyDecisionRecords, active call counts, agent heartbeats, occupancy mappings. | Detects overdial ceiling violations, stale agent heartbeats, orphan answered calls, and Safety rejection bypasses. |

---

## 4. Telemetry Boundary Guarantees

The `ReadOnlyTelemetryService` enforces the following boundaries:
1. **Immutable Snapshots:** Data is copied into frozen dataclass instances (`TelemetrySnapshot`, `CampaignTelemetrySnapshot`, etc.). Mutation attempts immediately raise frozen dataclass errors.
2. **Read-Only Session Lifecycles:** Queries execute strictly bounded `SELECT` statements. ORM sessions are managed internally and never exposed or leaked to agents.
3. **No PII Exposure:** Telemetry queries omit sensitive borrower PII (names, raw phone numbers, credit scores). Only IDs, state enums, and counts are transmitted.
4. **Credential Isolation:** Carrier API keys, webhook signing secrets, and authentication credentials are excluded from telemetry models.
5. **Bounded Queries:** Historical queries are constrained (`limit=50` or `10`, `history_window=15 minutes`) preventing query timeouts from impacting operational latency.
6. **Explicit Incompleteness:** If any query fails, the snapshot explicitly sets `is_complete=False` and appends missing fields to `missing_fields`.

---

## 5. Explainability Engines

Explainability generators are strictly deterministic and mathematically faithful to source records:
- **`PacingExplainer`:** Deconstructs the EWMA turnover calculation ($A_a$, $\hat{A}_f$, $(C_r + C_i) \cdot R_{ans}$, $S_{margin}$, $F_{latency}$, $F_{abandon}$, $C_{sample}$). Never invents numerical values.
- **`SafetyExplainer`:** Translates `SafetyDecisionResult` into human-readable narratives explaining why batches were approved, reduced, rejected, or routed to progressive fallback.
- **`ProviderExplainer`:** Explains carrier latency, submission errors, timeouts, and circuit transitions.
- **`ReconciliationExplainer`:** Clarifies missing carrier evidence for unresolved calls and specifies prioritized investigation steps for human operators.

---

## 6. How to Safely Add a Future Supervisory Agent

To extend the system with a new supervisory agent (e.g. `ComplianceAuditorAgent`):
1. **Inherit from `ISupervisoryAgent`:** Implement `agent_name` and `async def evaluate(self, telemetry: TelemetrySnapshot, correlation_id: str) -> SupervisoryResult`.
2. **Consume Only `TelemetrySnapshot`:** Do not add database sessions, write repositories, or operational clients to the agent's constructor.
3. **Output Structured `SupervisoryResult`:** Return strictly typed `Finding` and `Recommendation` objects. Ensure `is_executable=False` on all recommendations.
4. **Register with `SupervisoryOrchestrator`:** Add the agent instance to `self._agents` in `src/smartdialer/application/supervision/orchestrator.py`.
5. **Add Non-Bypassability Tests:** Verify in `tests/unit/test_supervisory_non_bypassability.py` that the new agent cannot modify operational state.
