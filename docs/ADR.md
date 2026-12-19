# Architecture Decision Records (ADRs)

> **Architectural Decisions, Technical Rationale, Trade-Offs, and System Consequences for SmartDialer**

---

## Index of Architectural Decisions

- [ADR-001: Dual Support for SQLite and PostgreSQL 16](#adr-001-dual-support-for-sqlite-and-postgresql-16)
- [ADR-002: PostgreSQL Row Locking and `SKIP LOCKED` for Multi-Worker Concurrency](#adr-002-postgresql-row-locking-and-skip-locked-for-multi-worker-concurrency)
- [ADR-003: Atomic Conditional Compare-And-Swap (CAS) for Agent and Lead Allocation](#adr-003-atomic-conditional-compare-and-swap-cas-for-agent-and-lead-allocation)
- [ADR-004: Transactional Outbox Pattern for Decoupled Telephony Dispatch](#adr-004-transactional-outbox-pattern-for-decoupled-telephony-dispatch)
- [ADR-005: Persistent Idempotency Keys Across Allocation and Webhook Ingestion](#adr-005-persistent-idempotency-keys-across-allocation-and-webhook-ingestion)
- [ADR-006: Quarantine and Reconciliation for Uncertain Provider Submissions (No Blind Retries)](#adr-006-quarantine-and-reconciliation-for-uncertain-provider-submissions-no-blind-retries)
- [ADR-007: Non-Bypassable Separation Between Pacing Engine and Safety Controller](#adr-007-non-bypassable-separation-between-pacing-engine-and-safety-controller)
- [ADR-008: Strictly Read-Only Observational Supervisory Agents](#adr-008-strictly-read-only-observational-supervisory-agents)
- [ADR-009: Deterministic Discrete-Event Scheduling for Simulation](#adr-009-deterministic-discrete-event-scheduling-for-simulation)
- [ADR-010: Telecom Carrier Network I/O Strictly Outside Database Transactions](#adr-010-telecom-carrier-network-io-strictly-outside-database-transactions)

---

## ADR-001: Dual Support for SQLite and PostgreSQL 16

### Context
Developing, evaluating, and testing distributed systems often incurs high environmental overhead. Requiring an external database container for every single unit test slows down developer velocity and CI/CD pipelines. However, SQLite lacks true multi-worker concurrency and native row-level locking primitives required for production scale.

### Decision
Support dual database engines via SQLAlchemy 2.0 async abstractions:
1. **SQLite with WAL Mode (`sqlite+aiosqlite`)** as the default zero-dependency local development and unit test database.
2. **PostgreSQL 16 (`postgresql+asyncpg`)** as the production target and concurrency test environment.

### Alternatives Considered
- *PostgreSQL only:* Forces developers and CI to run Docker containers even for 10ms unit tests.
- *SQLite only:* Fails to satisfy production requirements; SQLite table-level locks serialize all writes.

### Trade-Offs
- Requires dialect-aware logic for database features (e.g. `SKIP LOCKED` vs CAS; partial index syntax).
- Requires running dual regression suites to ensure feature parity across both dialects.

### Consequences
Zero-friction setup for new developers (`pytest` passes 319 tests locally without external services), while simultaneously validating production row-level concurrency on PostgreSQL 16.

---

## ADR-002: PostgreSQL Row Locking and `SKIP LOCKED` for Multi-Worker Concurrency

### Context
When multiple worker processes execute allocation cycles against the same campaign, multiple workers often attempt to reserve the same top-priority leads or available agents simultaneously. Without specialized locking, workers experience severe lock contention, query timeouts, and deadlocks.

### Decision
In PostgreSQL environments, use `SELECT ... FOR UPDATE SKIP LOCKED` during agent reservation, lead selection, and outbox batch processing.

### Alternatives Considered
- *Pessimistic `FOR UPDATE` without `SKIP LOCKED`:* Causes competing workers to block waiting on each other, reducing throughput and frequently triggering deadlocks.
- *Redis distributed locks (Redlock):* Adds an external dependency, increases operational complexity, and decouples lock state from transactional database consistency.

### Trade-Offs
- Binds concurrency behavior to PostgreSQL; cannot be replicated identically in SQLite without application-level CAS fallback.

### Consequences
Workers atomically claim disjoint partitions of available agents and leads in parallel with zero deadlocks and zero cross-worker latency.

---

## ADR-003: Atomic Conditional Compare-And-Swap (CAS) for Agent and Lead Allocation

### Context
In distributed environments, a race condition where two workers simultaneously observe the same agent as `AVAILABLE` must never result in both workers allocating that agent.

### Decision
Implement allocation state transitions as atomic conditional updates (Compare-And-Swap):
```sql
UPDATE agents
SET status = 'RESERVED', reservation_lease_expires_at = :lease_expiry, version = version + 1
WHERE id = :agent_id AND status = 'AVAILABLE';
```
The application evaluates the updated row count. If `rowcount == 0`, the reservation lost the race and is safely aborted.

### Alternatives Considered
- *Application-level in-memory mutexes:* Only work within a single process; completely ineffective across multiple worker nodes.
- *Optimistic locking with rollback on commit:* Wastes database cycles rolling back large transactions instead of pinpointed conditional checks.

### Trade-Offs
- Requires tracking row count and handling retry logic at the application layer.

### Consequences
Guarantees absolute atomicity at the database engine level across both SQLite and PostgreSQL.

---

## ADR-004: Transactional Outbox Pattern for Decoupled Telephony Dispatch

### Context
When a call is authorized and allocated, the system must inform the telecom provider. Calling the provider API directly inside the allocation database transaction creates an atomic distributed transaction hazard: if the database transaction commits but the network fails, or if the network succeeds but the database transaction rolls back, data corruption occurs.

### Decision
Adopt the **Transactional Outbox Pattern**:
1. Within the database transaction, write an outbox event to `outbox_events` (`status='PENDING'`) alongside the agent/call reservation.
2. Commit the database transaction immediately.
3. An asynchronous worker (`OutboxDispatcher`) polls `outbox_events`, dispatches the HTTP call to the telecom provider, and updates the outbox record to `PUBLISHED`.

### Alternatives Considered
- *Direct RPC call before database commit:* Provider dials the handset, but if database commit fails, the dialer loses all record of the active call.
- *Direct RPC call after database commit:* If the worker crashes immediately following commit, the allocated call sits in limbo and is never dispatched.

### Trade-Offs
- Introduces slight asynchronous latency between allocation and network dispatch (typically $< 20\text{ms}$).
- Requires a background dispatcher worker process.

### Consequences
Completely decouples database transactions from carrier latency. Eliminates thread starvation and database connection pool exhaustion.

---

## ADR-005: Persistent Idempotency Keys Across Allocation and Webhook Ingestion

### Context
Network retries from outbox dispatchers or duplicate webhook deliveries from telecom carriers can cause duplicate calls or duplicate state transitions.

### Decision
Generate and persist deterministic idempotency keys:
1. Outbound outbox events carry an `idempotency_key = "alloc_{campaign_id}_{agent_id}_{borrower_id}_{timestamp}"` sent in carrier dispatch headers.
2. Inbound webhook events are stored in `provider_events` with a composite unique index on `(provider_name, event_id)`.

### Alternatives Considered
- *In-memory deduplication caches (e.g. Redis LRU):* Lost upon application restart or worker crash, leading to duplicate processing.
- *Blindly trusting carrier delivery guarantees:* Unrealistic; carrier documentation explicitly warns that webhooks may be delivered multiple times.

### Trade-Offs
- Requires table storage for event history and unique index overhead.

### Consequences
Guarantees at-least-once delivery with exactly-once processing semantics across network boundaries.

---

## ADR-006: Quarantine and Reconciliation for Uncertain Provider Submissions (No Blind Retries)

### Context
When an HTTP dispatch request to a telecom provider encounters a network timeout (e.g. after 5 seconds), the system has no knowledge of whether the provider initiated the call leg. Blindly retrying the call risks placing duplicate phone calls to the borrower. Blindly marking the call `FAILED` risks leaving an active carrier call with no assigned agent.

### Decision
Never retry or fail an uncertain submission automatically:
1. Transition the call to `SUBMISSION_UNKNOWN`.
2. Transition the assigned agent to `AGENT_OCCUPANCY_UNKNOWN` (quarantined).
3. Enqueue the call into `RECONCILIATION_REQUIRED` for background verification.
4. Only release the agent when the carrier explicitly confirms call termination.

### Alternatives Considered
- *Blind automatic retry:* Violates collections regulations by placing simultaneous repeated calls to debtors.
- *Optimistic agent release:* Causes severe orphan connected call violations if the borrower answers.

### Trade-Offs
- Quarantining an agent temporarily reduces available dialer capacity while reconciliation runs.

### Consequences
Preserves the Zero-Orphan Invariant under all network failure conditions. Protects regulatory compliance at the cost of transient capacity reduction.

---

## ADR-007: Non-Bypassable Separation Between Pacing Engine and Safety Controller

### Context
Predictive pacing algorithms rely on statistical approximations and dynamic feedback loops. If pacing logic has direct access to dispatch APIs, bugs or sudden statistical drift (e.g., answer rate drops from 70% to 10%) can trigger severe overdialing.

### Decision
Enforce a non-bypassable architectural barrier between Pacing and Safety:
$$\text{Campaign} \longrightarrow \text{Pacing Engine} \longrightarrow \mathbf{\text{Safety Controller}} \longrightarrow \text{Call Allocator} \longrightarrow \text{Outbox}$$
The Pacing Engine only outputs advisory `PacingProposal` value objects. The `CallAllocator` strictly requires a validated `SafetyAuthorization` token.

### Alternatives Considered
- *Unified Pacing & Safety class:* High risk of developer shortcuts or conditional flags disabling safety checks.
- *Post-dispatch safety reconciliation:* Too late; calls are already ringing on borrower handsets.

### Trade-Offs
- Adds a small processing step to every dialing iteration.

### Consequences
The predictive algorithm cannot bypass safety even if misconfigured. The Safety Controller provides a deterministic, mathematically verifiable guarantee of compliance.

---

## ADR-008: Strictly Read-Only Observational Supervisory Agents

### Context
Automated systems benefit from AI/agentic monitoring to explain anomalies and diagnose drift. However, granting autonomous agents write permissions to adjust dialing parameters or kill campaigns introduces non-deterministic execution hazards.

### Decision
Implement supervisory agents as **strictly read-only observers**:
1. Agents receive an immutable `TelemetrySnapshot`.
2. Agents have no write access to database sessions, pacing configuration, or dispatch pipelines.
3. Agents communicate solely by publishing explainable `AnomalyAlert` records to an `IAlertSink`.

### Alternatives Considered
- *Autonomous closed-loop agentic control:* Agents automatically mutate campaign dialing rates or trip circuit breakers. Rejected due to unpredictability and lack of deterministic safety guarantees.

### Trade-Offs
- Human operators must review supervisory recommendations to execute corrective campaign adjustments.

### Consequences
The core dialing pipeline remains 100% deterministic and auditable, while operators receive rich, real-time diagnostic explanations.

---

## ADR-009: Deterministic Discrete-Event Scheduling for Simulation

### Context
Verifying dialer safety under edge-case conditions (e.g. carrier outages, burst answers, agent dropouts) using wall-clock tests is slow, non-deterministic, and prone to flaky CI failures.

### Decision
Build a custom **Discrete-Event Simulation Engine** (`smartdialer.simulation`):
1. Uses a virtual discrete clock advancing from event to event ($t_{i+1} = t_{\text{event}}$).
2. Seeded pseudorandom number generation (`seed=42`) for 100% reproducible execution traces.
3. Invariant assertions executed after every single event.

### Alternatives Considered
- *Real-time async sleep simulation:* Takes hours to simulate large campaigns and suffers from OS thread scheduling jitter.
- *Third-party simulation frameworks (e.g. SimPy):* Adds external dependency with friction integrating SQLAlchemy domain models.

### Trade-Offs
- Requires maintaining simulated provider and clock abstractions alongside production implementations.

### Consequences
Simulates 1-hour multi-agent campaigns in $< 2$ seconds. Guarantees deterministic, reproducible safety proofs in automated test suites.

---

## ADR-010: Telecom Carrier Network I/O Strictly Outside Database Transactions

### Context
Telecom carrier HTTP APIs exhibit high tail latencies (500ms to 5,000ms). Holding an open database transaction while awaiting a carrier HTTP response holds database connection pool slots and row locks open.

### Decision
Under no circumstances may a remote telecom carrier API call occur within an active database transaction. All carrier I/O is performed by the `OutboxDispatcher` or `RecoveryService` strictly between short, independent database transactions.

### Alternatives Considered
- *Synchronous HTTP call inside transaction:* Simple to write, but leads to catastrophic database connection starvation under carrier latency spikes.

### Trade-Offs
- Requires managing intermediate call states (`RESERVED`, `SUBMISSION_UNKNOWN`) across multiple transactions.

### Consequences
Database transactions commit in $< 5\text{ms}$. Carrier network slowdowns have zero impact on database throughput or connection pool availability.

---

## ADR-011: Redis 7 as Advisory Presence & Rate-Limiting Layer (PostgreSQL Remains Authoritative)

### Context
Querying live agent availability and heartbeat freshness across thousands of agents in PostgreSQL incurs $O(N)$ table/index scans on every pacing tick. Simultaneously, endpoints such as `POST /api/dialer/run` and carrier webhook ingestion benefit from fast distributed rate limiting and short-TTL caching. However, introducing Redis as a single point of truth for safety decisions would create split-brain and stale-cache overdial risks.

### Decision
Introduce Redis 7 (`smartdialer.infrastructure.redis`) strictly as an **advisory performance and protection layer**:
1. **`AgentPresenceStore`:** Maintains per-campaign heartbeat `ZSET`s and `AVAILABLE` `SET`s for $O(\log N)$ fresh-agent lookups, with automatic PostgreSQL fallback when Redis is unavailable or unpopulated.
2. **`RedisRateLimiter` & `RedisCache`:** Fixed-window atomic counters (failing open on Redis outage) and short-TTL JSON caches with fast-fail `0.5s` socket timeouts.
3. **Authoritative Safety Boundary:** `SafetyController.build_authoritative_state()` **always** queries PostgreSQL directly before authorizing any call batch.

### Consequences
- Pacing and presence queries scale cleanly while Redis outages degrade `/health/ready` to `200 DEGRADED` without stopping safe dialing or weakening any safety invariant.

---

## ADR-012: Independent API and Background Worker Processes

### Context
Running background outbox dispatch, recovery sweeps, and campaign scheduling inside the ASGI API process ties worker scaling to HTTP request replicas and risks duplicate background loops when horizontally scaling the API.

### Decision
Separate the runtime into two independent processes sharing the same multi-stage `python:3.12-slim` Docker image:
1. **API Process (`uvicorn smartdialer.main:app`):** Handles HTTP requests, auth/RBAC, webhook ingestion, and Prometheus `/metrics` (`RUN_WORKERS_IN_API=false` in Compose/production).
2. **Worker Process (`python -m smartdialer.worker`):** Runs `OutboxDispatcherService`, `RecoveryService`, and optional `CampaignSchedulerService` with graceful `SIGINT`/`SIGTERM` shutdown.

### Consequences
- API and worker tiers scale and restart independently; transactional outbox leases and `SKIP LOCKED` allow safe multi-worker concurrency.

---

## ADR-013: Calibrated ML Answer-Probability Prediction with Drift-Gated EWMA Fallback

### Context
Pure EWMA pacing adapts reactively after call outcomes arrive, but cannot incorporate temporal patterns (hour-of-day, day-of-week), attempt decay, cooldown spacing, or campaign segment differences ahead of time. Conversely, an uncalibrated or drifted ML model could overestimate or underestimate answer probabilities and trigger unsafe overdialing if allowed to bypass safety controls.

### Decision
Introduce a `scikit-learn` ML pipeline (`smartdialer.ml`) as an **advisory probability estimator** upstream of `PredictivePacingEngine`:
1. **Chronological Training & Calibration:** Evaluate `LogisticRegression` vs. `CalibratedHistGradientBoosting` on a chronological split using ROC-AUC, Brier score, and Expected Calibration Error (ECE); persist the lowest-Brier artifact + schema hash (`is_synthetic_data: true` explicitly stamped).
2. **Closed-Loop Feedback & Drift Gate:** Log predictions to `ml_predictions`, backfill `actual_answered` on terminal call events, and compute rolling Brier/calibration gap/PSI via `DriftMonitor`.
3. **Automatic `EWMA_FALLBACK` & Non-Bypassable Gate:** Missing/corrupt artifacts, schema mismatches, runtime errors, or detected drift automatically fall back to `EWMAEstimator`. Outputs are clamped to `[0.01, 0.99]` and always gated by `SafetyController`.

### Consequences
- Zero train/serve skew, explicit synthetic data transparency, and guaranteed zero-downtime fallback to deterministic EWMA if ML degrades.

---

## ADR-014: Bounded LangGraph Investigator with Deterministic Fallback & Zero Dispatch Authority

### Context
Deterministic supervisory rules accurately flag threshold breaches, but operators still need synthesized root-cause narratives, cross-signal correlation (provider health + ML drift + reconciliation), and persistent context across sweeps — without ever granting an LLM permission to dispatch calls or mutate protected call/agent states.

### Decision
Implement a stateful **LangGraph** workflow (`smartdialer.agentic`) on top of the existing 5 `ISupervisoryAgent` classes:
1. **Provider-Agnostic LLM + Fallback:** Supports Gemini (`langchain-google-genai`), OpenAI, and Anthropic with structured Pydantic outputs and automatic deterministic fallback when keys are absent or calls fail.
2. **Read-Only Tooling & Guardrail Node:** Every `referenced_call_id` is verified against observed tool outputs (stripping hallucinations), PII is scrubbed, and `is_executable` is forced `False`.
3. **80/20 Risk Routing & LangFuse:** `LOW` risk investigations auto-triage; `MEDIUM+` escalate to `approval_requests` (`PENDING`). Traces and human feedback scores flow to LangFuse (no-op when unconfigured).

### Consequences
- Continuous, observable, failure-isolated AI investigations that remain 100% testable in CI without external LLM or LangFuse credentials.

---

## ADR-015: 4-Job GitHub Actions CI & Split API/Worker Production Topology

### Context
Running background outbox/recovery loops inside API web workers causes duplicate polling and unpredictable scaling. Additionally, mock/SQLite-only CI hides PostgreSQL partial unique index, `SKIP LOCKED`, and Redis Lua/ZSET integration bugs.

### Decision
1. **Split Process Runtime (`RUN_WORKERS_IN_API=false`):** `api` serves FastAPI HTTP/metrics/auth; `worker` runs `python -m smartdialer.worker` independently for outbox dispatch, recovery fencing, and agent sweeps. Both share the same non-root `Dockerfile`.
2. **4-Job CI Pipeline (`.github/workflows/ci.yml`):** Run `backend-lint-and-unit` (`ruff`, 350 pytest, 13 agent evals), `backend-integration` (live `postgres:16-alpine` + `redis:7-alpine`, Alembic migrations, 20 integration tests), `frontend` (`tsc --noEmit`, Vitest, Vite build), and `docker-build` on every push/PR to `main`.
3. **Production Secret Guard (`docker-compose.prod.yml`):** Fail fast via `Settings.validate_production_secrets()` when `APP_ENV=production` has dev passwords, short JWT secrets, or wildcard CORS.

### Consequences
- Every commit to `main` is verified against real PostgreSQL 16, Redis 7, and container builds, and production deploys enforce non-default secrets.
