# Supervision, Anomaly Detection & Alerting Guide

**SmartDialer Prototype — Operational Supervision & Anomaly Invariants**  
**Role:** Principal AI Systems Architect & Distributed Systems Engineer  
**Status:** FULLY IMPLEMENTED & VERIFIED  

---

## 1. Canonical Anomaly Detection & Severity Matrix

The supervisory layer implements deterministic anomaly detection across ten mandatory operational categories. Thresholds are configurable via `AnomalyThresholds`.

| # | Anomaly Type (`AnomalyType`) | Default Trigger Threshold | Severity | Source Supervisory Agent |
| :---: | :--- | :--- | :---: | :--- |
| **1** | `SUDDEN_ANSWER_RATE_CHANGE` | EWMA answer rate $> 60\%$ or $< 5\%$ with $\ge 10$ historical samples | **WARNING** | `PacingAnalystAgent` |
| **2** | `PROVIDER_LATENCY_SPIKE` | Carrier submission latency $\ge 300\text{ms}$ (Warning/High), $\ge 800\text{ms}$ (Critical) | **HIGH / CRITICAL** | `ProviderHealthAgent` |
| **3** | `PROVIDER_FAILURE_RATE_SPIKE` | Carrier submission error rate $\ge 10\%$ in sliding observation window | **HIGH** | `ProviderHealthAgent` |
| **4** | `CIRCUIT_BREAKER_OPEN` | Provider circuit breaker transitioned to `OPEN` (consecutive failures exceeded) | **CRITICAL** | `ProviderHealthAgent` |
| **5** | `WEBHOOK_PROCESSING_BACKLOG` | Unprocessed webhook events $\ge 20$ or oldest pending age $\ge 10.0\text{s}$ | **HIGH** | `ProviderHealthAgent` |
| **6** | `RECONCILIATION_BACKLOG` | Unresolved call count $\ge 5$ or oldest unresolved age $\ge 120.0\text{s}$ | **HIGH** | `ReconciliationAgent` |
| **7** | `EXCESSIVE_SUBMISSION_UNKNOWN` | Calls in `SUBMISSION_UNKNOWN` status $\ge 3$ in flight | **CRITICAL** | `ProviderHealthAgent` |
| **8** | `EXCESSIVE_STALE_HEARTBEATS` | Available agents with heartbeat age $> 45\text{s} \ge 2$ | **HIGH** | `SafetyAuditAgent` |
| **9** | `CAMPAIGN_THROUGHPUT_COLLAPSE` | Call terminal failure rate $\ge 50\%$ across $\ge 10$ terminal calls | **HIGH** | `CampaignSupervisorAgent` |
| **10** | `SAFETY_INVARIANT_VIOLATION` | Active calls exceed `max_concurrent_calls` OR orphan answered calls detected | **CRITICAL** | `SafetyAuditAgent` |

---

## 2. Alert Idempotency & Lifecycle

### Idempotency Guarantee
Repeated polling of active anomalies must **never generate unbounded duplicate alerts**.

The persistence sinks (`InMemoryAlertSink` and PostgreSQL `DatabaseAlertSink`) enforce deduplication:
- **Composite Key:** `(campaign_id, anomaly_type)` where `status = 'ACTIVE'`.
- **Active Refresh:** When an anomaly is detected on successive cycles, the existing alert record is refreshed with updated timestamps (`detected_at`) and recent evidence payloads. The primary `alert_id` is preserved.
- **Resolution:** When an anomaly condition clears or an operator resolves the alert, its status transitions to `RESOLVED` (`resolved_at = NOW()`).
- **Recurrence:** If a previously resolved anomaly recurs after resolution, a **new active alert** is created with a fresh `alert_id`, ensuring full audit traceability.

### Failure Isolation
If the persistent alert sink experiences database contention or temporary failure:
- The error is logged with stack trace.
- The sink returns `False`, leaving the failure observable.
- **The operational dialing path and call allocator are never blocked or aborted.**

---

## 3. Supervisory Orchestrator Lifecycle

The `SupervisoryOrchestrator` coordinates the observational pipeline:

```mermaid
sequenceDiagram
    autonumber
    participant Client as REST Client / Poller
    participant SO as SupervisoryOrchestrator
    participant ROTS as ReadOnlyTelemetryService
    participant Agents as Five Supervisory Agents
    participant AD as AnomalyDetector
    participant AS as AlertSink (PostgreSQL)

    Client->>SO: run_assessment(campaign_id, correlation_id)
    Note over SO: Acquire non-overlapping run lock for campaign
    SO->>ROTS: get_telemetry_snapshot(campaign_id)
    ROTS-->>SO: Return immutable TelemetrySnapshot
    
    par Parallel Agent Execution with 2.0s Timeout
        SO->>Agents: CampaignSupervisorAgent.evaluate()
        SO->>Agents: PacingAnalystAgent.evaluate()
        SO->>Agents: ProviderHealthAgent.evaluate()
        SO->>Agents: ReconciliationAgent.evaluate()
        SO->>Agents: SafetyAuditAgent.evaluate()
    end
    Agents-->>SO: Return SupervisoryResult per agent (or timeout fallback)

    SO->>AD: detect_anomalies(telemetry, agent_results)
    AD-->>SO: Return detected AnomalyAlert list

    loop For each detected alert
        SO->>AS: emit_alert(alert) [Idempotent Upsert]
        AS-->>SO: Success boolean
    end

    SO->>AS: get_active_alerts(campaign_id)
    AS-->>SO: Return active alerts
    SO-->>Client: ConsolidatedSupervisoryReport
```

---

## 4. Read-Only Supervision API Reference

All supervisory endpoints use strictly read-only HTTP methods (`GET`). Any `POST`, `PUT`, or `DELETE` attempt returns `HTTP 405 Method Not Allowed`.

### Endpoints

| Endpoint | Method | Response Model | Description |
| :--- | :---: | :--- | :--- |
| `/api/supervision/status` | `GET` | `SystemSupervisionStatusResponse` | High-level system supervisory health, alert counts, and unresolved queues. |
| `/api/supervision/campaigns/{id}` | `GET` | `ConsolidatedReportResponse` | Comprehensive supervisory report with findings and recommendations from all 5 agents. |
| `/api/supervision/campaigns/{id}/alerts` | `GET` | `List[AnomalyAlertSchema]` | Active anomaly alerts for a specific campaign. |
| `/api/supervision/reconciliation` | `GET` | `ReconciliationSupervisionResponse` | Prioritized case investigations for unresolved, escalated, and quarantined calls. |
| `/api/supervision/providers` | `GET` | `ProviderHealthResponse` | Telecom provider reliability, round-trip latencies, and circuit breaker states. |
| `/api/supervision/safety-audit` | `GET` | `SafetyAuditResponse` | Independent audit results across runtime safety invariants. |

---

## 5. Known Limitations

1. **Advisory Boundary:** Supervisory agents can recommend throttling or secondary provider failover, but human operators must execute manual configuration changes.
2. **Telemetry Sampling Window:** Agent evaluations occur over snapshots spanning 15-minute history windows; real-time microsecond transients between sampling cycles are smoothed.
3. **No External Push Notifications:** In this milestone, alerts are stored in the database and exposed via REST APIs. External SMS, email, and PagerDuty webhooks will be evaluated in future operational tooling.
