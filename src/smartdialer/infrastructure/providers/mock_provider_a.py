"""MockProviderA — Fast, deterministic, and reliable carrier simulation."""
import asyncio
import hashlib
import hmac
import os
import time
from typing import Optional, Dict, Any, Union, Set, Tuple
import uuid

from smartdialer.infrastructure.providers.base import (
    ITelecomProvider,
    InitiateCallRequest,
    InitiateCallResponse,
    CancelCallRequest,
    CancelCallResponse,
    CallStatusRequest,
    CallStatusResponse,
    ProviderSubmissionOutcome,
    ProviderCancellationOutcome,
    ProviderCallStatus,
)


class MockProviderA(ITelecomProvider):
    """
    Tier-1 Fast and Reliable Telecom Provider implementation.
    
    Characteristics:
    - Low, deterministic latency.
    - Idempotent submission and cancellation caching.
    - Configurable rejection and error simulation for testing.
    """

    def __init__(
        self,
        name: str = "mock_a",
        latency_seconds: float = 0.01,
        simulate_reject: bool = False,
        rejection_code: str = "CARRIER_REJECTED",
        rejection_message: str = "Call rejected by destination carrier",
        rejection_numbers: Optional[Set[str]] = None,
        cancellation_outcome: ProviderCancellationOutcome = ProviderCancellationOutcome.CONFIRMED,
        fail_infra: bool = False,
        webhook_secret: str = "secret-mock-a",
    ):
        self._name = name
        self.latency_seconds = latency_seconds
        self.simulate_reject = simulate_reject
        self.rejection_code = rejection_code
        self.rejection_message = rejection_message
        self.rejection_numbers = rejection_numbers or set()
        self.cancellation_outcome = cancellation_outcome
        self.fail_infra = fail_infra
        self.webhook_secret = webhook_secret

        # Internal state store for idempotency and status query verification
        self._calls_by_key: Dict[str, Dict[str, Any]] = {}
        self._calls_by_provider_id: Dict[str, Dict[str, Any]] = {}
        self._cancellations: Dict[str, CancelCallResponse] = {}

        # Telemetry
        self._total_requests = 0
        self._total_accepted = 0
        self._total_rejected = 0
        self._total_cancelled = 0

    @property
    def name(self) -> str:
        return self._name

    async def initiate_call(self, request: InitiateCallRequest) -> InitiateCallResponse:
        self._total_requests += 1
        start_time = time.monotonic()

        if self.latency_seconds > 0:
            await asyncio.sleep(self.latency_seconds)

        elapsed_ms = (time.monotonic() - start_time) * 1000.0

        # Idempotency check: if this key was already seen, return the exact same response
        if request.idempotency_key in self._calls_by_key:
            record = self._calls_by_key[request.idempotency_key]
            return InitiateCallResponse(
                outcome=record["outcome"],
                provider_call_id=record["provider_call_id"],
                error_code=record.get("error_code"),
                error_message=record.get("error_message"),
                latency_ms=elapsed_ms,
                raw_payload={"reused_idempotency_key": True, "cached": True},
            )

        # Infrastructure outage simulation
        if self.fail_infra:
            self._total_rejected += 1
            return InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.UNKNOWN,
                provider_call_id=None,
                error_code="CARRIER_OUTAGE",
                error_message="Provider infrastructure network outage",
                latency_ms=elapsed_ms,
            )

        # Business or simulated rejection check
        if self.simulate_reject or request.phone_number in self.rejection_numbers:
            self._total_rejected += 1
            response = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.REJECTED,
                provider_call_id=None,
                error_code=self.rejection_code,
                error_message=self.rejection_message,
                latency_ms=elapsed_ms,
            )
            self._calls_by_key[request.idempotency_key] = {
                "outcome": response.outcome,
                "provider_call_id": None,
                "error_code": response.error_code,
                "error_message": response.error_message,
                "status": ProviderCallStatus.TERMINATED,
            }
            return response

        # Successful acceptance
        provider_call_id = f"mock_a_{uuid.uuid4().hex[:16]}"
        self._total_accepted += 1
        record = {
            "outcome": ProviderSubmissionOutcome.ACCEPTED,
            "provider_call_id": provider_call_id,
            "call_id": request.call_id,
            "campaign_id": request.campaign_id,
            "idempotency_key": request.idempotency_key,
            "phone_number": request.phone_number,
            "status": ProviderCallStatus.INITIATED,
            "created_at": time.time(),
        }
        self._calls_by_key[request.idempotency_key] = record
        self._calls_by_provider_id[provider_call_id] = record

        return InitiateCallResponse(
            outcome=ProviderSubmissionOutcome.ACCEPTED,
            provider_call_id=provider_call_id,
            latency_ms=elapsed_ms,
            raw_payload={"carrier": self._name, "segment": "tier1"},
        )

    async def cancel_call(self, request: Union[CancelCallRequest, str]) -> CancelCallResponse:
        self._total_cancelled += 1
        start_time = time.monotonic()

        if isinstance(request, str):
            provider_call_id = request
            key = f"cancel_{provider_call_id}"
        else:
            provider_call_id = request.provider_call_id
            key = request.idempotency_key or f"cancel_{provider_call_id}"

        if self.latency_seconds > 0:
            await asyncio.sleep(self.latency_seconds)

        elapsed_ms = (time.monotonic() - start_time) * 1000.0

        if key in self._cancellations:
            return self._cancellations[key]

        if provider_call_id and provider_call_id in self._calls_by_provider_id:
            self._calls_by_provider_id[provider_call_id]["status"] = ProviderCallStatus.TERMINATED

        resp = CancelCallResponse(
            outcome=self.cancellation_outcome,
            provider_call_id=provider_call_id,
            latency_ms=elapsed_ms,
        )
        self._cancellations[key] = resp
        return resp

    async def get_call_status(self, request: Union[CallStatusRequest, str]) -> CallStatusResponse:
        start_time = time.monotonic()
        if isinstance(request, str):
            provider_call_id = request
            idempotency_key = None
        else:
            provider_call_id = request.provider_call_id
            idempotency_key = request.idempotency_key

        if self.latency_seconds > 0:
            await asyncio.sleep(self.latency_seconds)

        elapsed_ms = (time.monotonic() - start_time) * 1000.0

        record = None
        if provider_call_id and provider_call_id in self._calls_by_provider_id:
            record = self._calls_by_provider_id[provider_call_id]
        elif idempotency_key and idempotency_key in self._calls_by_key:
            record = self._calls_by_key[idempotency_key]

        if not record:
            return CallStatusResponse(
                status=ProviderCallStatus.NOT_FOUND,
                provider_call_id=provider_call_id,
                details="Call not found with carrier",
                latency_ms=elapsed_ms,
            )

        return CallStatusResponse(
            status=record["status"],
            provider_call_id=record.get("provider_call_id"),
            latency_ms=elapsed_ms,
        )

    def get_health_metrics(self) -> Dict[str, Any]:
        return {
            "name": self._name,
            "total_requests": self._total_requests,
            "total_accepted": self._total_accepted,
            "total_rejected": self._total_rejected,
            "total_cancelled": self._total_cancelled,
            "active_cached_calls": len(self._calls_by_key),
        }

    def create_signature(
        self,
        raw_payload: bytes,
        timestamp: Optional[float] = None,
    ) -> Tuple[str, Dict[str, str]]:
        """
        Generate authoritative provider webhook signature and headers with cryptographic timestamp binding.
        Canonical message format: f"{timestamp}." + raw_payload
        Signature = sha256 hex digest of HMAC-SHA256(secret, canonical_message)
        """
        now_ts = timestamp if timestamp is not None else time.time()
        ts_str = str(int(now_ts))
        canonical = f"{ts_str}.".encode("utf-8") + raw_payload
        mac = hmac.new(
            self.webhook_secret.encode("utf-8"),
            canonical,
            hashlib.sha256,
        ).hexdigest()
        headers = {
            "X-Provider-Signature": f"sha256={mac}",
            "X-Provider-Timestamp": ts_str,
        }
        return mac, headers

    def verify_webhook_signature(self, raw_payload: bytes, headers: Dict[str, str]) -> bool:
        normalized_headers = {k.lower(): v for k, v in headers.items()}
        signature = (
            normalized_headers.get("x-provider-signature")
            or normalized_headers.get("x-signature")
            or normalized_headers.get("authorization")
        )
        if not signature:
            return False

        # Replay protection: validate timestamp tolerance if timestamp header present
        timestamp_str = (
            normalized_headers.get("x-provider-timestamp")
            or normalized_headers.get("x-signature-timestamp")
            or normalized_headers.get("x-timestamp")
        )
        if timestamp_str:
            try:
                req_ts = float(timestamp_str)
                now_ts = time.time()
                # 300-second (5 min) tolerance window
                if abs(now_ts - req_ts) > 300.0:
                    return False
            except (ValueError, TypeError):
                return False

        if signature.startswith("sha256="):
            signature = signature[7:]

        # 1. Deterministic test/dev token shortcuts are strictly disabled in production
        if os.getenv("APP_ENV", "development").strip().lower() != "production":
            expected_token = f"test-sig-{self._name}"
            if hmac.compare_digest(signature, expected_token):
                return True
            if hmac.compare_digest(signature, f"Bearer {self.webhook_secret}"):
                return True
            if hmac.compare_digest(signature, self.webhook_secret):
                return True

        # 2. Cryptographic HMAC verification with canonical timestamp binding
        # When timestamp is present, HMAC MUST cover the canonical timestamp-plus-body message.
        # This prevents replay attacks that alter the timestamp while preserving the signature.
        if timestamp_str:
            canonical_bytes = f"{timestamp_str}.".encode("utf-8") + raw_payload
            expected_mac = hmac.new(
                self.webhook_secret.encode("utf-8"),
                canonical_bytes,
                hashlib.sha256,
            ).hexdigest()
            return hmac.compare_digest(signature, expected_mac)

        # 3. Fallback for un-timestamped legacy requests: HMAC over raw_payload alone
        expected_raw_mac = hmac.new(
            self.webhook_secret.encode("utf-8"),
            raw_payload,
            hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(signature, expected_raw_mac)
