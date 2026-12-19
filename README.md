# SmartDialer

> **High-Throughput Distributed Progressive & Predictive Outbound Telephony Engine with Non-Bypassable Safety Controller, Atomic Concurrency, Transactional Outbox, and Supervisory Telemetry**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![SQLAlchemy 2.x](https://img.shields.io/badge/SQLAlchemy-2.x-red.svg)](https://www.sqlalchemy.org/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791.svg)](https://www.postgresql.org/)
[![SQLite WAL](https://img.shields.io/badge/SQLite-WAL--Mode-003B57.svg)](https://www.sqlite.org/)
[![Prometheus](https://img.shields.io/badge/Metrics-Prometheus-e6522c.svg)](https://prometheus.io/)

---

## 1. Project Overview

### What SmartDialer Solves
In debt collections and contact center operations, manual dialing wastes up to 60–70% of an agent's workday on unanswered calls, voicemail drops, busy signals, and disconnected numbers. Outbound dialers automate this workflow, but naive automation introduces severe compliance and operational risks.

SmartDialer provides a mathematically grounded, concurrency-safe outbound dialing platform that maximizes agent talk-time utilization while strictly enforcing regulatory compliance:
- **Zero Orphan Connected Calls:** No borrower call is ever connected without an eligible, available agent verified in real time.
- **FTC/FCC Compliance Enforcement:** The system strictly clamps abandonment rates below the 3.0% regulatory ceiling (`MAX_PERMITTED_ABANDON_RATE=0.03`).
- **Non-Bypassable Authorization:** Predictive algorithms are purely advisory and cannot dispatch calls directly. Every dialing proposal passes through an authoritative, deterministic Safety Controller.

### Why Agent Utilization Matters in Collections
Agent compensation represents over 70% of collections operational expenditure. When agents sit idle waiting for manual ring tones:
1. Contact efficiency per shift collapses.
2. Promise-to-pay (PTP) conversion rates decline due to delayed debtor touchpoints.
3. Operating margins erode rapidly.

Predictive dialing keeps agents continuously engaged by initiating outbound calls before agents become free, calibrated against expected borrower answer rates and remaining call durations.

### Progressive vs. Predictive Dialing

| Metric / Dimension | Progressive Dialing | Predictive Dialing |
| :--- | :--- | :--- |
| **Pacing Model** | 1 available agent $\to$ at most 1 outbound call | Dispatches $M$ calls ahead of agent availability based on answer probability ($P_{\text{ans}}$) and expected completion times ($T_{\text{talk}}$) |
| **Idle Agent Waste** | High (agents wait through dial, ring, and failed attempt phases) | Low (outbound calls are timed to connect immediately as agents finish calls) |
| **Orphan Call Risk** | Zero by construction ($M \le N_{\text{avail}}$) | Non-zero without strict safety gating (if more borrowers answer than free agents exist) |
| **System Behavior** | Deterministic 1:1 reservation | Statistical scheduling clamped by non-bypassable real-time safety controller |

### How the Safety Controller Prevents Unsafe Dialing
The predictive pacing algorithm calculates an aggressive dialing rate using Exponentially Weighted Moving Average (EWMA) answer rates and Erlang-C queue approximations. However, **the pacing algorithm never has permission to dispatch calls directly**.

The architectural chain strictly enforces:
$$\text{Campaign} \longrightarrow \text{Pacing Engine} \longrightarrow \mathbf{\text{Safety Controller}} \longrightarrow \text{Call Allocator} \longrightarrow \text{Outbox} \longrightarrow \text{Telecom Provider}$$

The Safety Controller evaluates proposals against live database state:
1. **Capacity Authorization:** Clamps proposals so active in-flight calls plus proposals cannot exceed agent capacity ($N_{\text{active\_calls}} + M_{\text{auth}} \le \lfloor N_{\text{eligible\_agents}} \times \text{OverdialRatio} \rfloor$).
2. **Heartbeat Freshness:** Excludes agents whose heartbeat is older than 45 seconds (`DEFAULT_HEARTBEAT_TIMEOUT_SECONDS=45`).
3. **Emergency Progressive Fallback:** If agent drop rate exceeds 30% (`AGENT_DROP_RATE_EMERGENCY_THRESHOLD=0.30`) or provider error rate exceeds 25% (`PROVIDER_OUTAGE_ERROR_RATE_THRESHOLD=0.25`), predictive mode is instantly demoted to 1:1 progressive dialing.
4. **Decision Outcomes:** Can `APPROVE`, `REDUCE`, `REJECT`, or force `PROGRESSIVE_FALLBACK`.

### Main Architectural Differentiators
1. **Zero-Orphan Database Invariant:** Enforced at the relational storage level using a partial unique index (`idx_calls_active_agent`) ensuring no agent can ever hold more than one non-terminal call.
2. **Transactional Outbox Decoupling:** Database transactions commit state locally before any telecom network call occurs. Slow carrier round-trips (500ms–2000ms) never hold database locks.
3. **Authoritative 5-Point Handset Bridge Validation:** When a borrower answers, the system validates agent status, agent heartbeat freshness, campaign active state, and absence of active conflicting calls before executing the audio bridge.
4. **Quarantined Occupancy Management:** Ambiguous provider timeouts (`SUBMISSION_UNKNOWN`, `CANCEL_REQUESTED`) do not release agent reservations. The agent remains quarantined until authoritative carrier termination is confirmed.
5. **Read-Only Supervisory Telemetry:** Specialized AI supervisory agents inspect metrics out-of-band to detect drift and explain anomalies without write or dispatch permissions.

---

## 2. Features

- **Progressive Allocation Engine:** Deterministic 1:1 agent-to-call matching using row-level conditional updates (CAS) and time-bounded leases.
- **Predictive Pacing Engine:** Explainable statistical pacing driven by EWMA answer rates, average handle times, active in-flight calls, and agent capacity.
- **Non-Bypassable Safety Controller:** Independent real-time verification and mathematical clamping of all outbound call volumes.
- **Atomic Concurrency Control:** Support for PostgreSQL row locking (`SELECT ... FOR UPDATE SKIP LOCKED`) and SQLite WAL busy-timeout retry handling.
- **Robust State Machines:** Formal Agent FSM (9 states) and Call FSM (14 states) with monotonic ordinal progression ranking to withstand duplicate and out-of-order carrier webhooks.
- **Pluggable Telecom Abstraction:** Dual mock provider implementations (`MockProviderA` fast/reliable; `MockProviderB` high latency/duplicate webhooks/out-of-order events/timeouts) with carrier cancellation protocols.
- **Transactional Outbox Dispatcher:** Polling and background dispatch worker with exponential backoff and cryptographic HMAC SHA-256 webhook authentication.
- **Automated Recovery & Reconciliation:** Background daemon sweeping expired leases, quenched unknown submissions, and ambiguous call states.
- **Supervisory Agentic Architecture:** 5 read-only supervisory observers (Campaign Supervisor, Pacing Analyst, Provider Health, Reconciliation, Safety Audit) generating explainable diagnostics.
- **Discrete-Event Simulation Suite:** Reproducible simulation engine verifying Scenarios A–D, safety invariant proofs, and load benchmarks up to 10,000 agents.

---

## 3. Technology Stack

- **Runtime:** Python 3.11+ (Tested and verified on Python 3.13.7)
- **Web Framework:** FastAPI `0.110.0`
- **ASGI Server:** Uvicorn `0.28.0`
- **ORM & Data Layer:** SQLAlchemy `2.0.28` (AsyncIO dialect)
- **Database Drivers:**
  - `aiosqlite 0.20.0` (Development & zero-dependency local testing with WAL mode)
  - `asyncpg 0.29.0` (Production-grade PostgreSQL 16 driver)
- **Data Validation & Settings:** Pydantic `2.6.4` & Pydantic-Settings `2.2.1`
- **Database Migrations:** Alembic `1.13.1`
- **HTTP Client:** HTTPX `0.27.0`
- **Testing Framework:** Pytest `8.1.1` & Pytest-AsyncIO `0.23.6`
- **Infrastructure:** Docker Engine & PostgreSQL 16 Container

---

## 4. Architecture Overview

```mermaid
flowchart TD
    subgraph Client & Management
        API[Campaign & Dialer API]
        SUP_API[Supervisory Telemetry API]
    end

    subgraph Core Dialing Pipeline
        Pacing[Predictive Pacing Engine\nEWMA + Erlang-C]
        Safety[Safety Controller\nIndependent Authorization Gate]
        Alloc[Call Allocator\nAtomic CAS + Leases]
    end

    subgraph Persistence Layer
        DB[(PostgreSQL 16 / SQLite WAL\nidx_calls_active_agent)]
        OutboxTable[(Transactional Outbox)]
    end

    subgraph Telecom Dispatch & Event Ingestion
        Dispatcher[Outbox Dispatcher Daemon]
        ProviderAdapter[Telecom Provider Interface]
        Carriers[Mock Provider A / B / Plivo]
        WebhookAPI[Inbound Webhook API\nHMAC Authentication]
        EventProc[Provider Event Processor\nMonotonic Ordinal FSM]
    end

    subgraph Recovery & Supervision
        RecoveryService[Background Recovery Daemon\nSweep Stale Leases & Reconcile]
        SupervisoryLayer[Supervisory Orchestrator\n5 Read-Only Diagnostic Agents]
    end

    API -->|1. Run Cycle| Pacing
    Pacing -->|2. Dialing Proposal| Safety
    Safety -->|3. Approved Quota| Alloc
    Alloc -->|4. Reserve Agent & Lead| DB
    Alloc -->|5. Write Outbox Record| OutboxTable

    OutboxTable -.->|Poll & Lock| Dispatcher
    Dispatcher -->|6. Dispatch Outside Tx| ProviderAdapter
    ProviderAdapter -->|7. Telephony API| Carriers

    Carriers -.->|8. Async Webhooks| WebhookAPI
    WebhookAPI -->|9. Verify HMAC & Ingest| EventProc
    EventProc -->|10. Monotonic FSM Update| DB

    RecoveryService -.->|Periodic Sweep| DB
    DB -.->|Read-Only Telemetry| SupervisoryLayer
    SupervisoryLayer -.->|Expose Health & Explanations| SUP_API
```

For complete architectural details, see [docs/ARCHITECTURE.md](file:///d:/Javed/CredResolve/docs/ARCHITECTURE.md).

---

## 5. Prerequisites

- **Python:** Version 3.11 or higher (Python 3.13 recommended)
- **Docker & Docker Compose:** Required for running live PostgreSQL 16 integration tests
- **Git:** For source control and cloning
- **Operating System:** Linux, macOS, or Windows (PowerShell)

---

## 6. Local Setup

### 1. Clone the Repository
```bash
git clone <repository_url> CredResolve
cd CredResolve
```

### 2. Create and Activate a Virtual Environment
**On Linux/macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```
**On Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Install Dependencies & Package (Editable Mode)
```bash
pip install --upgrade pip
pip install -r requirements-dev.txt
pip install --no-build-isolation --no-deps -e .
```

### 4. Configure Environment Variables
Copy the template configuration:
```bash
cp .env.example .env
```
Default `.env` configuration uses SQLite WAL mode out of the box with zero setup required. In production (`APP_ENV=production`), override all default secrets (`JWT_SECRET`, account passwords, webhook secrets) and set explicit `CORS_ORIGINS`.

### 5. Start PostgreSQL via Docker (Optional for Live Multi-Worker Concurrency)
To run live PostgreSQL integration tests or run the production database:
```bash
docker run -d --name smartdialer-postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=smartdialer_test -p 5432:5432 postgres:16
```
Verify the container status:
```bash
docker ps --filter "name=smartdialer-postgres"
```

### 6. Apply Database Migrations & Seed Demo Data
```bash
python -m alembic upgrade head
python scripts/seed_demo.py
```

### 7. Start the Application (API + Standalone Worker)
In terminal 1 (FastAPI server):
```bash
uvicorn smartdialer.main:app --host 0.0.0.0 --port 8000 --reload
```
In terminal 2 (Background worker running Outbox Dispatcher, Recovery Service, and optional Campaign Scheduler):
```bash
python -m smartdialer.worker
```

### 8. Access API Documentation & Observability
Once running, open your browser:
- **Interactive Swagger UI:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **ReDoc Documentation:** [http://localhost:8000/redoc](http://localhost:8000/redoc)
- **System Health Endpoint:** [http://localhost:8000/health](http://localhost:8000/health)
- **Readiness Endpoint (live DB probe):** [http://localhost:8000/health/ready](http://localhost:8000/health/ready)
- **Prometheus Metrics:** [http://localhost:8000/metrics](http://localhost:8000/metrics)

### 9. Authenticate for API Calls
Management endpoints require a Bearer JWT (obtain via `POST /api/auth/token` using credentials configured in `.env`) or `X-API-Key` if `API_KEY_ADMIN` is set. Roles: `admin`, `supervisor` (read + operate), and `viewer` (read-only).

### 10. Run the Test Suite
**SQLite Unit, Concurrency, API & Simulation Tests:**
```bash
python -m pytest tests/unit tests/concurrency tests/api tests/simulation -v
```

**Live PostgreSQL 16 Integration Tests:**
```bash
# On Linux/macOS
export POSTGRES_TEST_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
python -m pytest tests/integration/ -v

# On Windows (PowerShell)
$env:POSTGRES_TEST_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
python -m pytest tests/integration/ -v
```

### 10. Run Discrete Simulations & Load Benchmarks
Execute all scenarios (A–D), progressive vs. predictive comparisons, and scale benchmarks (100, 1k, 10k agents):
```bash
python src/smartdialer/simulation/run_all.py
```
Generated benchmark reports will be saved to `simulation/results/`.

---

## 7. Configuration Reference

All settings can be overridden via environment variables or a `.env` file:

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `APP_NAME` | `SmartDialer` | Application identifier |
| `APP_ENV` | `development` | Deployment environment (`development`, `staging`, `production`) |
| `DEBUG` | `true` | Detailed error reporting and debug logs |
| `HOST` | `0.0.0.0` | API bind address |
| `PORT` | `8000` | API listen port |
| `DATABASE_URL` | `sqlite+aiosqlite:///./smartdialer.db` | Primary async database connection string |
| `POSTGRES_TEST_URL` | *(None)* | Dedicated test connection string for PostgreSQL integration tests |
| `DEFAULT_HEARTBEAT_TIMEOUT_SECONDS` | `45` | Window beyond which an agent heartbeat is deemed stale |
| `DEFAULT_STALE_RESERVATION_TIMEOUT_SECONDS` | `30` | Expiry duration for unclaimed agent/lead reservation leases |
| `DEFAULT_IN_FLIGHT_TIMEOUT_SECONDS` | `60` | Threshold after which in-flight call without webhooks enters recovery |
| `DEFAULT_COOLDOWN_PERIOD_SECONDS` | `300` | Waiting period before retrying an unanswered borrower |
| `DEFAULT_MAX_ATTEMPTS_PER_BORROWER` | `3` | Maximum call attempts per borrower record |
| `MAX_OVERDIAL_RATIO` | `3.0` | Upper bound clamp for predictive dialing multiplier |
| `MAX_PERMITTED_ABANDON_RATE` | `0.03` | Regulatory maximum abandonment rate (3.0%) |
| `PROVIDER_OUTAGE_ERROR_RATE_THRESHOLD` | `0.25` | Carrier error rate triggering circuit trip and fallback |
| `AGENT_DROP_RATE_EMERGENCY_THRESHOLD` | `0.30` | Sudden agent departure rate triggering progressive fallback |

---

## 8. API Documentation

### Core Endpoints

#### 1. Execute Dialer Cycle
- **Endpoint:** `POST /api/dialer/run`
- **Auth:** `Authorization: Bearer <jwt>` (`admin` or `supervisor`)
- **Description:** Triggers a single dialing iteration: calculates pacing proposal (optionally capped by `overdial_multiplier`), authorizes through the non-bypassable Safety Controller, and atomically reserves agents and leads into the transactional outbox.
- **Request Body:**
```json
{
  "campaign_id": 1,
  "overdial_multiplier": 1.5
}
```
- **Response Shape (HTTP 200 OK):**
```json
{
  "campaign_id": 1,
  "decision": "REDUCE",
  "proposed_calls": 6,
  "authorized_calls": 4,
  "allocated_calls": 4,
  "available_agents": 4,
  "ringing_calls": 0,
  "reason": "Clamped by available capacity ceiling (4 free agents).",
  "decision_timestamp": "2026-12-19T14:00:00Z",
  "allocated_call_ids": [101, 102, 103, 104]
}
```

#### 2. Agent Heartbeat
- **Endpoint:** `POST /api/agents/{agent_id}/heartbeat`
- **Auth:** `Authorization: Bearer <jwt>` (`admin` or `supervisor`)
- **Description:** Updates agent heartbeat timestamp to maintain reservation eligibility.
- **Response Shape (HTTP 200 OK):**
```json
{
  "agent_id": 12,
  "last_heartbeat_at": "2026-12-19T14:00:00Z",
  "status": "AVAILABLE"
}
```

#### 3. List Live Calls (PII-Masked)
- **Endpoint:** `GET /api/calls?campaign_id=1&status=RINGING&limit=50&offset=0`
- **Auth:** `Authorization: Bearer <jwt>` (`admin`, `supervisor`, or `viewer`)
- **Description:** Returns paginated call records with masked borrower name and phone number.

#### 4. Ingest Carrier Webhook
- **Endpoint:** `POST /api/providers/{name}/events`
- **Description:** Ingests asynchronous carrier lifecycle webhook (`RINGING`, `ANSWERED`, `COMPLETED`, `FAILED`). Authenticates via HMAC SHA-256 (+ timestamp binding) and applies monotonic state transition.
- **Headers:** `X-Provider-Signature: sha256=<hex_digest>`, `X-Provider-Timestamp: <unix_ts>`
- **Request Body:**
```json
{
  "event_id": "evt_998822",
  "provider_call_id": "call_leg_abc123",
  "event_type": "ANSWERED",
  "timestamp": "2026-12-19T14:00:05Z"
}
```
- **Response Shape (HTTP 200 OK):**
```json
{
  "status": "PROCESSED",
  "outcome": "TRANSITION_APPLIED",
  "applied": true,
  "event_id": 42,
  "call_id": 101,
  "previous_status": "RINGING",
  "new_status": "ANSWERED",
  "message": "Transition applied."
}
```

#### 5. Supervisory Campaign Health Assessment
- **Endpoint:** `GET /api/supervision/campaigns/{campaign_id}`
- **Auth:** `Authorization: Bearer <jwt>` (`admin`, `supervisor`, or `viewer`)
- **Description:** Runs an out-of-band diagnostic assessment across all 5 read-only supervisory agents. Cannot alter operational state.
- **Response Shape (HTTP 200 OK):**
```json
{
  "report_id": "sup_rep_123abc",
  "campaign_id": 1,
  "timestamp": "2026-12-19T14:00:10Z",
  "overall_status": "HEALTHY",
  "agent_results": {
    "CampaignSupervisorAgent": { "status": "HEALTHY", "findings": [] },
    "PacingAnalystAgent": { "status": "HEALTHY", "findings": [] },
    "ProviderHealthAgent": { "status": "HEALTHY", "findings": [] },
    "ReconciliationAgent": { "status": "HEALTHY", "findings": [] },
    "SafetyAuditAgent": { "status": "HEALTHY", "findings": [] }
  },
  "active_alerts": [],
  "correlation_id": "corr_camp_1_abc123",
  "is_complete": true,
  "degraded_reasons": []
}
```

---

## 9. Testing & Verification

SmartDialer employs an exhaustive multi-tier testing strategy covering 333 test cases:

```
tests/
├── unit/                 # 188 unit tests covering FSMs, EWMA pacing, Safety Controller, Outbox, and Models
├── concurrency/          # 36 tests testing multithreaded and async race conditions in SQLite WAL
├── integration/          # 15 tests verifying live PostgreSQL 16 row locking, SKIP LOCKED, and partial indexes
├── simulation/           # 78 deterministic discrete-event tests verifying Scenarios A-D & invariants
└── api/                  # 16 FastAPI endpoint integration tests
```

### Test Categories Explained
- **Unit Tests:** Fast, isolated tests verifying state transition matrices, mathematical pacing formulas, circuit breaker state transitions, and HMAC signatures.
- **Concurrency Tests:** Spawns 20 concurrent tasks/threads attempting to reserve the exact same agent or lead simultaneously, proving zero double-reservations.
- **PostgreSQL 16 Integration Tests:** Validates physical constraint enforcement of `idx_calls_active_agent` and concurrent worker coordination using `SKIP LOCKED`.
- **Safety Invariant Tests:** Continuous runtime assertions verifying zero overdial violations, zero duplicate active calls, and zero orphan answered calls.

### Full Regression Command
```powershell
$env:POSTGRES_TEST_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/smartdialer_test"
python -m pytest -v
```

---

## 10. Known Limitations

In the interest of engineering transparency, the following prototype limitations are documented:
1. **Mock Telecom Providers:** The telecom abstraction includes realistic mock implementations (`MockProviderA` and `MockProviderB`) simulating latencies, drops, out-of-order deliveries, and timeouts. It does not connect to live telecom carriers (e.g., Plivo or Twilio) in this submission.
2. **10,000-Agent Load Benchmark:** The 10,000-agent load benchmark runs as a simulated smoke test to identify memory and lock contention bottlenecks; it does not represent production distributed throughput across a multi-node cluster.
3. **Application Authentication:** API endpoints currently operate with prototype authentication (API headers and HMAC webhook verification) rather than full enterprise OAuth2/OIDC RBAC.
4. **Single-Database Coordination:** In multi-worker deployments, workers coordinate via PostgreSQL row-level locks and transactional outbox rather than an external distributed message broker (e.g., Apache Kafka or Redis).

---

## 11. Documentation Directory

- **[docs/ARCHITECTURE.md](file:///d:/Javed/CredResolve/docs/ARCHITECTURE.md):** Complete High-Level and Low-Level Architecture, component interactions, and dataflow.
- **[docs/STATE_MACHINES.md](file:///d:/Javed/CredResolve/docs/STATE_MACHINES.md):** Formal Agent and Call Finite State Machines, transition matrices, and safety invariants.
- **[docs/ADR.md](file:///d:/Javed/CredResolve/docs/ADR.md):** 10 Architecture Decision Records documenting key design trade-offs.
- **[docs/SIMULATION_AND_BENCHMARKS.md](file:///d:/Javed/CredResolve/docs/SIMULATION_AND_BENCHMARKS.md):** Simulation results for Scenarios A–D, Progressive vs. Predictive analysis, and 100/1k/10k benchmarks.
- **[docs/INTERVIEW_PREPARATION.md](file:///d:/Javed/CredResolve/docs/INTERVIEW_PREPARATION.md):** Comprehensive interview defense guide with answers to all assignment questions and technical deep dives.
- **[docs/SUBMISSION_CHECKLIST.md](file:///d:/Javed/CredResolve/docs/SUBMISSION_CHECKLIST.md):** Traceability matrix mapping all requirements to source code and tests.
