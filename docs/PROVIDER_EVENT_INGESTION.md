# Telecom Provider Webhook Ingestion & Monotonic Event Ordering

**Document Version:** 1.0.0  
**Date:** 2026-11-25  
**Author:** Software Architecture Team  
**System:** SmartDialer Prototype — Milestone 5  

---

## 1. Overview & Architecture

SmartDialer ingests inbound telecom carrier webhook events via an authenticated, bounded, and database-enforced idempotent ingestion pipeline. Carrier events communicate real-time handset call progression (`INITIATED`, `RINGING`, `ANSWERED`, `BRIDGING`, `CONNECTED`, `COMPLETED`, `FAILED`, `CANCELLED`).

Because commercial carrier networks, SIP trunks, and webhook delivery infrastructures operate across distributed networks without guaranteed delivery order or exactly-once delivery semantics, the ingestion layer is architected under zero-trust assumptions regarding arrival order and duplicates:

```mermaid
sequenceDiagram
    autonumber
    participant Carrier as Telecom Carrier
    participant API as FastAPI Webhook Route (/api/providers/{name}/events)
    participant Provider as Telecom Provider Adapter
    participant DB as Persistent Database (SQLite WAL / PostgreSQL)
    participant Processor as ProviderEventProcessor
    participant FSM as CallStateMachine
    participant AgentBorrower as Agent & Borrower Entities

    Carrier->>API: POST /api/providers/{name}/events (Headers + Payload)
    API->>Provider: Validate provider & verify_webhook_signature(raw_payload, headers)
    alt Invalid Signature
        Provider-->>API: False
        API-->>Carrier: HTTP 401 Unauthorized
    else Valid Authentication
        Provider-->>API: True
        API->>Processor: ingest_and_process(name, payload, raw_payload)
        Processor->>DB: INSERT INTO provider_events (status=PENDING)
        alt Unique Constraint Conflict (Duplicate Delivery)
            DB-->>Processor: IntegrityError (provider_name, provider_event_id)
            Processor-->>API: Result(status=DUPLICATE, applied=False)
            API-->>Carrier: HTTP 200 OK (Duplicate Ignored)
        else Insert Succeeded
            Processor->>DB: Resolve CallRecord (by provider_call_id / idemp_key)
            Processor->>FSM: CallStateMachine.process_event(call, event_status)
            alt Monotonic Rank Valid & Transition Allowed
                FSM-->>Processor: TransitionResult(applied=True, new_status)
                Processor->>AgentBorrower: Update Agent & Borrower occupancy
                Processor->>DB: Commit Call, Agent, Borrower, and ProviderEventRecord
                Processor-->>API: Result(status=PROCESSED, applied=True)
                API-->>Carrier: HTTP 200 OK (Processed)
            else Out-of-Order or Terminal Immutable
                FSM-->>Processor: TransitionResult(applied=False, is_out_of_order/is_terminal)
                Processor->>DB: Update ProviderEventRecord(status=IGNORED, outcome)
                Processor-->>API: Result(status=IGNORED, applied=False)
                API-->>Carrier: HTTP 200 OK (Stale Event Ignored)
            end
        end
    end
```

---

## 2. Webhook Authentication Contract

All webhook traffic arriving at `POST /api/providers/{name}/events` must satisfy cryptographic signature verification before any database or domain processing occurs.

### 2.1 Interface Definition
The `ITelecomProvider` abstract interface declares:

```python
@abstractmethod
def verify_webhook_signature(self, raw_payload: bytes, headers: Dict[str, str]) -> bool:
    """
    Verify the authenticity and signature of an inbound carrier webhook event.
    Must use constant-time comparison (e.g. hmac.compare_digest) to prevent timing attacks.
    Never log secrets or raw authorization headers.
    """
    pass
```

### 2.2 Security Standards
1. **Constant-Time Comparison:** All token and signature checks use `hmac.compare_digest` to prevent timing side-channel attacks.
2. **Raw Byte Hashing:** HMAC signatures are computed strictly against unparsed `raw_payload: bytes` to prevent whitespace, formatting, or serialization divergences.
3. **No Secret Logging:** Shared webhook secrets and raw header credentials are never written to application logs, audit tables, or exception traces.

### 2.3 Provider Implementations
- **MockProviderA & MockProviderB:**
  - Header: `X-Provider-Signature` or `X-Signature` or `Authorization`.
  - Signature Format: `sha256=<hex_digest>` computed using the provider's shared secret (`hmac.new(secret, raw_payload, hashlib.sha256)`).
  - Test Bypass Token: In automated deterministic unit tests, a token matching `test-sig-{provider_name}` or `Bearer {secret}` is accepted.

---

## 3. Database-Enforced Idempotency & Fallback Identity

### 3.1 Composite Unique Index
Application-level duplicate checking is vulnerable to TOCTOU race conditions under high concurrent webhook bursts. Uniqueness is strictly enforced at the database engine level via composite unique index:

```sql
CREATE UNIQUE INDEX idx_provider_events_identity 
ON provider_events (provider_name, provider_event_id);
```

Supported and tested identically across **SQLite WAL** and **PostgreSQL 16**.

### 3.2 Deterministic Fallback Event Identity
If an upstream carrier fails to supply an explicit event identifier (`event_id` or `id`), the processor computes a deterministic SHA-256 fallback identity:

$$\text{Seed} = \text{provider\_name} : \text{provider\_call\_id} : \text{event\_type} : \text{sequence\_number} : \text{provider\_timestamp}$$

$$\text{provider\_event\_id} = \text{"gen\_"} + \text{SHA256}(\text{Seed})[:24]$$

This guarantees that duplicate deliveries of the same carrier notification without an ID yield identical derived identifiers and are safely intercepted by the unique index.

---

## 4. Monotonic Event Ordering & Call State Machine

### 4.1 Ordinal State Rank
Each call state is assigned an ordinal progression rank:

| Rank | Statuses |
| :---: | :--- |
| **0** | `QUEUED` |
| **1** | `RESERVED` |
| **2** | `INITIATED`, `SUBMISSION_UNKNOWN`, `RECONCILIATION_REQUIRED`, `RECONCILIATION_ESCALATED` |
| **3** | `RINGING` |
| **4** | `ANSWERED` |
| **5** | `BRIDGING` |
| **6** | `CONNECTED`, `CANCEL_REQUESTED` |
| **7** | `COMPLETED`, `FAILED`, `CANCELLED` (Terminal Absorbing) |

### 4.2 Ordering Invariants
1. **No Regressions:** An event with a rank strictly less than the call's current rank is classified as `OUT_OF_ORDER` and discarded without modifying the call (`applied=False`). For example, a delayed `RINGING` (rank 3) arriving after `CONNECTED` (rank 6) is safely ignored.
2. **Terminal State Immutability:** Terminal absorbing states (`COMPLETED`, `FAILED`, `CANCELLED`) can never be modified. Late webhooks arriving for a terminated call are recorded as `TERMINAL_IMMUTABLE` and discarded.
3. **Out-of-Order `COMPLETED` before `ANSWERED`:**
   - In networks where borrower hangup notifications outrace answer notifications, `COMPLETED` may arrive while the call is `INITIATED` or `RINGING`.
   - The processor inspects the payload for conversation duration (`talk_time` or `duration`). If $\text{talk\_time} > 0$, `answered_at` is preserved alongside `completed_at`.
   - The call transitions directly to `COMPLETED`.
   - If the delayed `ANSWERED` event subsequently arrives, the terminal check intercepts it. The call is never regressed to `ANSWERED`.
