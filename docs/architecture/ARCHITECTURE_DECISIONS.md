# Architecture Decision Records (ADRs)
## SmartDialer — Key Engineering Decisions, Trade-Offs & Rationale

**Document Version:** 1.1.0 (POST-AUDIT REVISED)  
**Date:** 2026-11-24  

---

## ADR-01: Programming Language & Core Framework (Python 3.11+ & FastAPI)
- **Status:** Accepted
- **Context:** The assignment asks for a clean, explainable, testable prototype that demonstrates deep distributed systems thinking.
- **Decision:** Use **Python 3.11+ with FastAPI and Asyncio**.
- **Reasoning:**
  1. Python offers superior expressiveness for statistical math (EWMA formulas) and supervisory explainability.
  2. FastAPI provides async high-concurrency throughput with native Pydantic v2 validation and automatic OpenAPI Swagger documentation.
  3. Avoids Java/Maven bloat while maintaining strict type hints.
- **Consequences:** CPU-bound tasks rely on async loops, but dialing is primarily I/O-bound (database queries and HTTP telecom network dispatch).

---

## ADR-02: Database & Persistence Strategy (SQLite WAL Local Default, PostgreSQL Production-Ready)
- **Status:** Accepted
- **Context:** The prototype must run effortlessly on another engineer's machine without forcing Docker/PostgreSQL setups, while maintaining full concurrency safety.
- **Decision:** Use **SQLAlchemy 2.0 Async ORM with SQLite (WAL mode) by default for zero-friction local execution, with transparent PostgreSQL compatibility via `DATABASE_URL`.**
- **Configuration Guarantees:**
  - **Local SQLite:** Initialized with `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA busy_timeout=30000;`, and `PRAGMA foreign_keys=ON;`. Uses `NullPool` to prevent connection locking across aiosqlite threads.
  - **Production PostgreSQL:** Activated via `DATABASE_URL=postgresql+asyncpg://...` using `QueuePool` and `with_for_update(skip_locked=True)`.

---

## ADR-03: Architectural Paradigm (Modular Monolith vs Microservices)
- **Status:** Accepted
- **Context:** The assignment explicitly warns: *"You don't have to use Kafka, Redis, microservices, etc. In fact, don't add technology just because it sounds impressive."* (Page 5).
- **Decision:** Build a **Modular Monolith** with strict domain layering.
- **Reasoning:**
  1. Calling pairs an agent and a borrower in sub-10 milliseconds. Microservices introduce network hops, distributed transaction coordination (Sagas/2PC), and partial failure modes during the critical allocation path.
  2. Domain modules (`smartdialer.domain`, `smartdialer.application`, `smartdialer.infrastructure`, `smartdialer.agentic`) keep boundaries clean while preserving in-memory speed and ACID database transactions.

---

## ADR-04: Non-Bypassable Independent Safety Controller Boundary
- **Status:** Accepted
- **Context:** Predictive pacing algorithms are statistical approximations. If a sudden surge in borrower answers occurs, agents cannot multiply. An abandoned call is a major compliance violation.
- **Decision:** Enforce an **Independent Safety Controller** as a mandatory, authoritative gate between the Pacing Engine and the Call Allocator.
- **Reasoning:**
  1. The Predictive Pacing Engine produces advisory proposals only and has no network client.
  2. The Call Allocator is programmatically prevented from reserving calls without a signed `SafetyEvaluationResult` from the Safety Controller.
  3. The Safety Controller queries authoritative database state in real-time and clamps or forces fallback deterministically.

---

## ADR-05: Transactional Outbox Pattern for Telecom Dispatch
- **Status:** Accepted
- **Context:** Telecom carriers frequently suffer network jitter (50ms to 2,500ms) or timeouts. Holding open an active SQL transaction during a slow carrier HTTP call exhausts connection pools and causes database starvation.
- **Decision:** Implement the **Transactional Outbox Pattern**.
- **Reasoning:**
  1. The pairing transaction atomically reserves the agent and borrower, writes the `CallRecord` in `RESERVED` status, writes an `OutboxEvent`, and **commits in <5ms**.
  2. A separate asynchronous worker dispatches the HTTP call to the telecom provider post-commit.
  3. Database throughput is completely decoupled from carrier network latency.

---

## ADR-06: Handling Provider Submission Uncertainty & Unknown Outcomes
- **Status:** Accepted
- **Context:** A network timeout during call placement does not mean the call failed; the provider may have launched the call. Blindly retrying causes dual ringing calls to the same borrower.
- **Decision:** Introduce explicit `SUBMISSION_UNKNOWN` and `RECONCILIATION_REQUIRED` states.
- **Reasoning:**
  1. If a timeout occurs during `place_call()`, the call enters `SUBMISSION_UNKNOWN`. The agent remains held under lease. The borrower is NOT retried.
  2. A background reconciliation service queries the provider status API using a deterministic idempotency key.
  3. If reconciliation confirms the call was not placed, the call is marked `FAILED` with `NO_PROVIDER_RECORD`. If reconciliation times out after 3 attempts, the call is marked `FAILED` with `RECONCILIATION_FAILED`. Safe fail-closed behavior is enforced.

---

## ADR-07: De-Scoping Agentic AI to Out-of-Band Explainability
- **Status:** Accepted
- **Context:** Balancing assignment focus between core distributed systems engineering and modern agentic architectures.
- **Decision:** De-scope the proposed 5-agent multi-agent system down to a single **PacingExplainer** utility operating strictly out-of-band.
- **Reasoning:**
  1. All safety-critical operations (recovery sweeps, heartbeat tracking, circuit breakers, allocation) must remain 100% deterministic Python services.
  2. The `PacingExplainer` inspects telemetry and provides human-readable explanations of pacing decisions for call center supervisors without participating in the execution path.
