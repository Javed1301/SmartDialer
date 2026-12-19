# Telecom Provider Architecture
## SmartDialer — Carrier Abstraction Layer, Circuit Breaker & Mock Providers

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Provider Abstraction Philosophy

A core requirement of enterprise telephony architecture is complete decoupling from underlying carriers (e.g. Twilio, Plivo, Vonage, Sinch, or SIP PBXs).

The dialer core interacts exclusively with a normalized interface: `ITelecomProvider`. Carrier-specific differences (status codes, webhook payload formats, authentication headers, error semantics) are normalized inside the provider adapter.

```mermaid
graph TD
    CA[Call Allocator / Outbox Dispatcher] --> TPR[Telecom Provider Registry]
    TPR --> CB[Provider Circuit Breaker]
    CB -->|Route Traffic| MPA[Mock Provider A<br/>Fast & Reliable]
    CB -->|Route Traffic| MPB[Mock Provider B<br/>Flaky & Latent]
    CB -.->|Canary Probing| HALF_OPEN[Half-Open State]
    MPA -.->|Normalize Events| EVP[Provider Event Processor]
    MPB -.->|Normalize Events| EVP
```

---

## 2. Interface Contract (`ITelecomProvider`)

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Dict, Any
from enum import Enum

class ProviderCallStatus(str, Enum):
    INITIATED = "INITIATED"
    RINGING = "RINGING"
    ANSWERED = "ANSWERED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"

@dataclass(frozen=True)
class OutboundCallRequest:
    call_id: int
    campaign_id: int
    borrower_phone: str
    caller_id: str
    idempotency_key: str
    callback_url: str

@dataclass(frozen=True)
class OutboundCallResponse:
    provider_call_id: str
    accepted: bool
    status: ProviderCallStatus
    error_code: Optional[str] = None
    latency_ms: int = 0

class ITelecomProvider(ABC):
    @abstractmethod
    def get_provider_id(self) -> str:
        """Returns unique identifier (e.g. 'provider_a', 'provider_b')."""
        pass

    @abstractmethod
    async def place_call(self, request: OutboundCallRequest) -> OutboundCallResponse:
        """Dispatches outbound call. Returns immediately with provider reference."""
        pass

    @abstractmethod
    async def cancel_call(self, provider_call_id: str) -> bool:
        """Requests carrier to cancel an in-flight ringing or queued call."""
        pass

    @abstractmethod
    async def query_call_status(self, provider_call_id: str) -> Optional[ProviderCallStatus]:
        """Queries current status during recovery when webhook was lost."""
        pass

    @abstractmethod
    def get_health_status(self) -> Dict[str, Any]:
        """Returns rolling error rate, current latency, and availability flag."""
        pass
```

---

## 3. Mock Provider Specifications

### 3.1 Mock Provider A (Fast & Reliable)
- **Profile:** Tier-1 Carrier.
- **Latency:** 15ms – 60ms average round-trip.
- **Reliability:** 99.5% uptime. Failure rate < 0.5% (occasional simulated busy signal).
- **Event Ordering:** Strictly monotonic. Events arrive in sequence: `INITIATED` $\to$ `RINGING` $\to$ `ANSWERED` $\to$ `COMPLETED`.
- **Duplicates:** Zero duplicate webhooks.

### 3.2 Mock Provider B (Flaky & Adversarial)
- **Profile:** Low-cost Tier-3 Carrier simulation for resilience verification.
- **Latency:** Highly variable jitter (300ms – 2,500ms).
- **Timeouts:** 10% of HTTP requests time out after 3,000ms.
- **Failure Rate:** 15% carrier reject rate (`CONGESTION`, `CARRIER_TEMP_UNAVAILABLE`).
- **Duplicates:** 15% probability of firing duplicate webhook callbacks with identical `provider_event_id`.
- **Out-of-Order Delivery:** 10% probability of delivering `COMPLETED` before `ANSWERED`, or delayed `RINGING` after call hangup.

---

## 4. Provider Circuit Breaker Specification

To protect dialing campaigns from cascading carrier outages, the system embeds a sliding-window circuit breaker:

- **State Transitions:**
  - `CLOSED` (Normal): All traffic routes to provider.
  - `OPEN` (Tripped): Triggered if **5 consecutive failures** occur or error rate exceeds **25%** over a 20-call window. All calls to this provider fail fast immediately.
  - `HALF_OPEN` (Probing): After a **15-second cool-off window**, 1 canary call is permitted. If successful, resets to `CLOSED`. If failed, reopens for 30 seconds.
- **Dialer Coordination:**
  - When the circuit breaker trips to `OPEN`, the `SafetyController` immediately detects this and forces a **PROGRESSIVE_FALLBACK** or halts new dialing batches, protecting the campaign from burning through leads.
