"""Telecom provider abstract interface and contract definitions."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Union

from smartdialer.domain.enums import CancellationOutcome


class ProviderSubmissionOutcome(str, Enum):
    """Normalized outcomes for call initiation requests."""
    ACCEPTED = "ACCEPTED"           # Carrier accepted request for dialing (HTTP 200/202)
    REJECTED = "REJECTED"           # Carrier definitively rejected request (e.g. invalid number, DNC)
    UNKNOWN = "UNKNOWN"             # Submission outcome unknown (network drop, 5xx, socket hangup)
    TIMEOUT = "TIMEOUT"             # Request timed out before carrier response was received


class ProviderCancellationOutcome(str, Enum):
    """Normalized outcomes for carrier call cancellation requests."""
    CONFIRMED = "CONFIRMED"         # Carrier confirmed call is authoritatively terminated
    ACCEPTED = "ACCEPTED"           # Carrier accepted cancel request, termination pending/unconfirmed
    UNKNOWN = "UNKNOWN"             # Cancellation outcome unknown (network drop, transport error)
    TIMEOUT = "TIMEOUT"             # Cancellation request timed out


class ProviderCallStatus(str, Enum):
    """Normalized carrier-side call status."""
    INITIATED = "INITIATED"
    RINGING = "RINGING"
    ANSWERED = "ANSWERED"
    ACTIVE = "ACTIVE"
    TERMINATED = "TERMINATED"
    CONFIRMED_ABSENCE = "CONFIRMED_ABSENCE"
    NOT_FOUND = "NOT_FOUND"
    UNKNOWN = "UNKNOWN"
    TIMEOUT = "TIMEOUT"


@dataclass(frozen=True)
class InitiateCallRequest:
    """Request payload for initiating an outbound call through a carrier."""
    call_id: int
    campaign_id: int
    borrower_id: int
    phone_number: str
    caller_id: str
    idempotency_key: str
    callback_url: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InitiateCallResponse:
    """Structured response from carrier call initiation."""
    outcome: ProviderSubmissionOutcome
    provider_call_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    latency_ms: float = 0.0
    raw_payload: Optional[Dict[str, Any]] = None

    @property
    def is_accepted(self) -> bool:
        return self.outcome == ProviderSubmissionOutcome.ACCEPTED

    @property
    def is_rejected(self) -> bool:
        return self.outcome == ProviderSubmissionOutcome.REJECTED

    @property
    def is_unknown(self) -> bool:
        return self.outcome in {ProviderSubmissionOutcome.UNKNOWN, ProviderSubmissionOutcome.TIMEOUT}

    @property
    def is_timeout(self) -> bool:
        return self.outcome == ProviderSubmissionOutcome.TIMEOUT

    @property
    def is_infrastructure_failure(self) -> bool:
        """True if the failure is attributable to provider infrastructure or network issues."""
        return self.outcome in {ProviderSubmissionOutcome.UNKNOWN, ProviderSubmissionOutcome.TIMEOUT} or (
            self.outcome == ProviderSubmissionOutcome.REJECTED
            and self.error_code in {"CARRIER_OUTAGE", "SERVICE_UNAVAILABLE", "503", "504", "500", "GATEWAY_TIMEOUT"}
        )


@dataclass(frozen=True)
class CancelCallRequest:
    """Request payload for cancelling an in-flight call."""
    idempotency_key: str
    provider_call_id: Optional[str] = None
    call_id: Optional[int] = None
    reason: Optional[str] = None


@dataclass(frozen=True)
class CancelCallResponse:
    """Structured response from carrier call cancellation."""
    outcome: ProviderCancellationOutcome
    provider_call_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    latency_ms: float = 0.0

    @property
    def is_confirmed(self) -> bool:
        return self.outcome == ProviderCancellationOutcome.CONFIRMED

    @property
    def is_accepted(self) -> bool:
        return self.outcome == ProviderCancellationOutcome.ACCEPTED

    @property
    def is_unknown(self) -> bool:
        return self.outcome in {ProviderCancellationOutcome.UNKNOWN, ProviderCancellationOutcome.TIMEOUT}

    @property
    def is_timeout(self) -> bool:
        return self.outcome == ProviderCancellationOutcome.TIMEOUT

    def to_cancellation_outcome(self) -> CancellationOutcome:
        """Map provider cancellation response to domain CancellationOutcome."""
        if self.outcome == ProviderCancellationOutcome.CONFIRMED:
            return CancellationOutcome.CONFIRMED_TERMINATED
        elif self.outcome == ProviderCancellationOutcome.ACCEPTED:
            return CancellationOutcome.ACCEPTED_PENDING_CONFIRMATION
        elif self.outcome == ProviderCancellationOutcome.TIMEOUT:
            return CancellationOutcome.TIMEOUT
        return CancellationOutcome.UNKNOWN_ERROR


@dataclass(frozen=True)
class CallStatusRequest:
    """Request payload for querying carrier call state."""
    idempotency_key: Optional[str] = None
    provider_call_id: Optional[str] = None
    call_id: Optional[int] = None
    elapsed_seconds: float = 0.0


@dataclass(frozen=True)
class CallStatusResponse:
    """Structured response representing carrier-side call state."""
    status: ProviderCallStatus
    provider_call_id: Optional[str] = None
    details: Optional[str] = None
    latency_ms: float = 0.0


class ITelecomProvider(ABC):
    """
    Abstract interface for telecom providers.
    
    Invariants:
    1. Zero leakage of SQLAlchemy models or database sessions into implementations.
    2. All operations must respect and reuse stable idempotency keys.
    3. An accepted response indicates remote submission accepted, NOT confirmed completion.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique provider identifier (e.g., 'mock_a', 'mock_b')."""
        pass

    @property
    def supports_idempotency(self) -> bool:
        """
        Indicates whether the remote carrier natively honors stable idempotency keys.
        
        Scope & Limitations:
        - When True: Re-submitting the same request with the same idempotency_key
          after a transport timeout or worker crash is guaranteed safe; the carrier
          will return the original call reference without establishing duplicate audio calls.
        - When False: The carrier does not support idempotency headers. Retrying an
          uncertain submission without prior authoritative status lookup carries a
          risk of establishing duplicate carrier calls.
        """
        return True

    @abstractmethod
    async def initiate_call(self, request: InitiateCallRequest) -> InitiateCallResponse:
        """
        Initiate an outbound call via the carrier.
        
        Must be strictly idempotent based on request.idempotency_key.
        """
        pass

    @abstractmethod
    async def cancel_call(self, request: Union[CancelCallRequest, str]) -> CancelCallResponse:
        """
        Request cancellation of an in-flight call.
        
        Accepts either CancelCallRequest or provider_call_id string.
        """
        pass

    @abstractmethod
    async def get_call_status(self, request: Union[CallStatusRequest, str]) -> CallStatusResponse:
        """
        Query provider for current call status during recovery or reconciliation.
        
        Accepts either CallStatusRequest or provider_call_id string.
        """
        pass

    @abstractmethod
    def get_health_metrics(self) -> Dict[str, Any]:
        """Return operational telemetry (call counts, error rate, average latency)."""
        pass

    @abstractmethod
    def verify_webhook_signature(self, raw_payload: bytes, headers: Dict[str, str]) -> bool:
        """
        Verify the authenticity and signature of an inbound carrier webhook event.

        Must use constant-time comparison (e.g. hmac.compare_digest) to prevent timing attacks.
        Never log secrets or raw authorization headers.
        """
        pass
