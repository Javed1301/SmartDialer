"""Simulated Telecom Provider conforming to ITelecomProvider with deterministic event scheduling."""
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import random
from typing import Optional, Dict, Any, Union, Set, Callable, Tuple
import uuid

from smartdialer.domain.enums import CancellationOutcome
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
from smartdialer.simulation.clock import SimulatedClock
from smartdialer.simulation.event_queue import SimulationEventQueue
from smartdialer.simulation.models import EventType, EventPriority, SimulationEvent


class SimulatedTelecomProvider(ITelecomProvider):
    """
    Deterministic simulated telecom provider conforming strictly to ITelecomProvider.
    
    Invariants:
    1. Zero time.sleep() or asyncio.sleep() — events are scheduled into SimulationEventQueue.
    2. Strict idempotency key handling across all retries.
    3. Deterministic probability draws controlled by a seeded Random instance.
    4. Supports latency spikes, outages, timeouts, rejections, duplicate, and out-of-order webhooks.
    5. Conforms fully to ITelecomProvider interface without requiring database access.
    """

    def __init__(
        self,
        name: str = "simulated_carrier",
        clock: Optional[SimulatedClock] = None,
        event_queue: Optional[SimulationEventQueue] = None,
        seed: int = 42,
        call_setup_latency_seconds: float = 0.5,
        default_answer_rate: float = 0.5,
        default_talk_time_seconds: float = 90.0,
        default_ring_duration_seconds: float = 15.0,
        provider_failure_rate: float = 0.0,
        provider_timeout_rate: float = 0.0,
        webhook_duplication_rate: float = 0.0,
        webhook_reorder_rate: float = 0.0,
        webhook_secret: str = "simulated_secret_token",
    ):
        self._name = name
        self._seed = seed
        self._clock = clock if clock is not None else SimulatedClock()
        self._event_queue = event_queue if event_queue is not None else SimulationEventQueue()
        self._rng = random.Random(seed)
        
        self.call_setup_latency_seconds = call_setup_latency_seconds
        self.answer_rate = default_answer_rate
        self.avg_talk_time_seconds = default_talk_time_seconds
        self.ring_duration_seconds = default_ring_duration_seconds
        self.provider_failure_rate = provider_failure_rate
        self.provider_timeout_rate = provider_timeout_rate
        self.webhook_duplication_rate = webhook_duplication_rate
        self.webhook_reorder_rate = webhook_reorder_rate
        self.webhook_secret = webhook_secret

        # Outage and mutation controls
        self._is_outage: bool = False
        self._latency_multiplier: float = 1.0

        # Dynamic parameter callback (for Scenario D temporal shifts)
        self.dynamic_condition_resolver: Optional[Callable[[float], Dict[str, Any]]] = None

        # State storage for idempotency and status queries
        self._cached_responses_by_idempotency: Dict[str, InitiateCallResponse] = {}
        self._calls_by_provider_id: Dict[str, Dict[str, Any]] = {}
        self._calls_by_call_id: Dict[int, Dict[str, Any]] = {}

        # Telemetry
        self._total_requests = 0
        self._total_accepted = 0
        self._total_rejected = 0
        self._total_timeouts = 0
        self._total_unknowns = 0
        self._total_webhooks_scheduled = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def supports_idempotency(self) -> bool:
        return True

    def set_outage(self, is_outage: bool) -> None:
        """Toggle carrier outage state."""
        self._is_outage = is_outage

    def set_latency_multiplier(self, multiplier: float) -> None:
        """Adjust latency multiplier for latency spike simulation."""
        self._latency_multiplier = max(0.1, multiplier)

    def bind_clock_and_queue(self, clock: SimulatedClock, queue: SimulationEventQueue) -> None:
        """Bind active clock and event queue."""
        self._clock = clock
        self._event_queue = queue

    def _get_borrower_rng(self, borrower_id: int) -> random.Random:
        """Derive a deterministic, independent PRNG stream for a specific borrower identity.
        
        Guarantees that:
        1. A given borrower receives identical answer outcome, ring duration, and talk duration
           across both Progressive and Predictive modes.
        2. Additional calls made by one mode do not perturb or advance the random sequence
           for any other borrower.
        """
        b_seed = (self._seed * 1000003 + (borrower_id or 1) * 10007 + 982451653) & 0xFFFFFFFF
        return random.Random(b_seed)

    async def initiate_call(self, request: InitiateCallRequest) -> InitiateCallResponse:
        """
        Initiate call on simulated carrier.
        
        Flow:
        1. Check idempotency.
        2. Evaluate active dynamic conditions (outage, latency, rates).
        3. Determine submission outcome (ACCEPTED, REJECTED, TIMEOUT, UNKNOWN).
        4. If ACCEPTED: schedule future provider events (RINGING, ANSWERED, COMPLETED, FAILED).
        5. Return structured InitiateCallResponse immediately.
        """
        self._total_requests += 1

        # 1. Idempotency Check
        if request.idempotency_key in self._cached_responses_by_idempotency:
            return self._cached_responses_by_idempotency[request.idempotency_key]

        # 2. Check dynamic conditions for current simulation second
        current_now = self._clock.now()
        elapsed_sec = self._clock.elapsed_seconds()
        
        active_outage = self._is_outage
        active_latency = self.call_setup_latency_seconds * self._latency_multiplier
        active_failure_rate = self.provider_failure_rate
        active_timeout_rate = self.provider_timeout_rate
        active_answer_rate = self.answer_rate
        active_talk_time = self.avg_talk_time_seconds

        if self.dynamic_condition_resolver:
            conds = self.dynamic_condition_resolver(elapsed_sec)
            if conds:
                if "is_outage" in conds:
                    active_outage = conds["is_outage"]
                if "provider_latency_seconds" in conds:
                    active_latency = conds["provider_latency_seconds"]
                if "provider_failure_rate" in conds:
                    active_failure_rate = conds["provider_failure_rate"]
                if "provider_timeout_rate" in conds:
                    active_timeout_rate = conds["provider_timeout_rate"]
                if "answer_rate" in conds:
                    active_answer_rate = conds["answer_rate"]
                if "avg_talk_time_seconds" in conds:
                    active_talk_time = conds["avg_talk_time_seconds"]

        # 3. Simulate Outage or Infrastructure Failure
        if active_outage:
            self._total_unknowns += 1
            resp = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.UNKNOWN,
                provider_call_id=None,
                error_code="CARRIER_OUTAGE",
                error_message="Simulated carrier infrastructure network outage",
                latency_ms=active_latency * 1000.0,
            )
            self._cached_responses_by_idempotency[request.idempotency_key] = resp
            return resp

        borrower_id = request.borrower_id or request.call_id
        b_rng = self._get_borrower_rng(borrower_id)

        # 4. Simulate Timeout
        if b_rng.random() < active_timeout_rate:
            self._total_timeouts += 1
            resp = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.TIMEOUT,
                provider_call_id=None,
                error_code="DISPATCHER_TIMEOUT",
                error_message="Provider submission socket timed out before acknowledgment",
                latency_ms=5000.0,
            )
            self._cached_responses_by_idempotency[request.idempotency_key] = resp
            return resp

        # 5. Simulate Definitive Carrier Rejection
        if b_rng.random() < active_failure_rate:
            self._total_rejected += 1
            resp = InitiateCallResponse(
                outcome=ProviderSubmissionOutcome.REJECTED,
                provider_call_id=None,
                error_code="DESTINATION_BUSY_OR_DNC",
                error_message="Carrier rejected call dispatch",
                latency_ms=active_latency * 1000.0,
            )
            self._cached_responses_by_idempotency[request.idempotency_key] = resp
            return resp

        # 6. Accepted Outcome: Generate Provider Call Reference
        self._total_accepted += 1
        provider_call_id = f"sim_{request.call_id}_{uuid.uuid4().hex[:10]}"
        resp = InitiateCallResponse(
            outcome=ProviderSubmissionOutcome.ACCEPTED,
            provider_call_id=provider_call_id,
            latency_ms=active_latency * 1000.0,
            raw_payload={"carrier": self._name, "simulated": True},
        )
        self._cached_responses_by_idempotency[request.idempotency_key] = resp

        # Store in provider internal registry
        call_info = {
            "call_id": request.call_id,
            "campaign_id": request.campaign_id,
            "borrower_id": request.borrower_id,
            "phone_number": request.phone_number,
            "idempotency_key": request.idempotency_key,
            "provider_call_id": provider_call_id,
            "carrier_status": ProviderCallStatus.INITIATED,
            "initiated_at": current_now,
            "answered_at": None,
            "completed_at": None,
            "talk_time": 0.0,
            "is_answered": False,
        }
        self._calls_by_provider_id[provider_call_id] = call_info
        self._calls_by_call_id[request.call_id] = call_info

        # 7. Schedule Future Discrete Events
        self._schedule_downstream_telephony_events(
            call_info=call_info,
            now=current_now,
            setup_latency=active_latency,
            answer_rate=active_answer_rate,
            avg_talk_time=active_talk_time,
        )

        return resp

    def _schedule_downstream_telephony_events(
        self,
        call_info: Dict[str, Any],
        now: datetime,
        setup_latency: float,
        answer_rate: float,
        avg_talk_time: float,
    ) -> None:
        """Schedule future telephony lifecycle and webhook events."""
        provider_call_id = call_info["provider_call_id"]
        call_id = call_info["call_id"]

        # Step 1: Schedule Ringing event at (now + setup_latency)
        ringing_time = now + timedelta(seconds=setup_latency)
        ringing_payload = {
            "provider_name": self._name,
            "provider_event_id": f"evt_ring_{uuid.uuid4().hex[:12]}",
            "provider_call_id": provider_call_id,
            "call_id": call_id,
            "event_type": "ringing",
            "timestamp": ringing_time.isoformat(),
        }
        self._event_queue.schedule(
            event_type=EventType.WEBHOOK_DELIVERY,
            timestamp=ringing_time,
            payload=ringing_payload,
            priority=EventPriority.HIGH,
            description=f"Ringing webhook for call {call_id}",
        )
        self._total_webhooks_scheduled += 1

        # Step 2: Determine if borrower answers using stable borrower PRNG
        borrower_id = call_info.get("borrower_id") or call_id
        b_rng = self._get_borrower_rng(borrower_id)
        is_answered = b_rng.random() < answer_rate
        call_info["is_answered"] = is_answered

        ring_duration = max(2.0, self.ring_duration_seconds * b_rng.uniform(0.6, 1.2))

        if is_answered:
            # Calculate talk time (using exponential distribution bounded by min 5s)
            sampled_talk_time = max(5.0, b_rng.expovariate(1.0 / max(1.0, avg_talk_time)))
            call_info["talk_time"] = round(sampled_talk_time, 2)

            answer_time = ringing_time + timedelta(seconds=ring_duration)
            call_info["answered_at"] = answer_time
            
            # Answer webhook
            answer_event_id = f"evt_ans_{uuid.uuid4().hex[:12]}"
            answer_payload = {
                "provider_name": self._name,
                "provider_event_id": answer_event_id,
                "provider_call_id": provider_call_id,
                "call_id": call_id,
                "event_type": "answered",
                "timestamp": answer_time.isoformat(),
            }

            # Bridging webhook (audio bridging initiated with agent)
            bridging_time = answer_time + timedelta(seconds=0.1)
            bridging_event_id = f"evt_brdg_{uuid.uuid4().hex[:12]}"
            bridging_payload = {
                "provider_name": self._name,
                "provider_event_id": bridging_event_id,
                "provider_call_id": provider_call_id,
                "call_id": call_id,
                "event_type": "bridging",
                "timestamp": bridging_time.isoformat(),
            }

            # Connected webhook (carrier confirms bridge audio established with agent)
            connected_time = answer_time + timedelta(seconds=0.2)
            connected_event_id = f"evt_conn_{uuid.uuid4().hex[:12]}"
            connected_payload = {
                "provider_name": self._name,
                "provider_event_id": connected_event_id,
                "provider_call_id": provider_call_id,
                "call_id": call_id,
                "event_type": "connected",
                "timestamp": connected_time.isoformat(),
            }

            # Completion webhook
            completed_time = answer_time + timedelta(seconds=sampled_talk_time)
            call_info["completed_at"] = completed_time
            completion_event_id = f"evt_comp_{uuid.uuid4().hex[:12]}"
            completion_payload = {
                "provider_name": self._name,
                "provider_event_id": completion_event_id,
                "provider_call_id": provider_call_id,
                "call_id": call_id,
                "event_type": "completed",
                "talk_time_seconds": round(sampled_talk_time, 2),
                "timestamp": completed_time.isoformat(),
            }

            # Check for Out-of-Order Webhook Delivery injection
            should_reorder = b_rng.random() < self.webhook_reorder_rate
            if should_reorder:
                # Deliver completed slightly before answered (or at exact same timestamp)
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=answer_time,
                    payload=completion_payload,
                    priority=EventPriority.HIGH,
                    description=f"Out-of-order completed webhook for call {call_id}",
                )
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=answer_time + timedelta(seconds=0.1),
                    payload=answer_payload,
                    priority=EventPriority.HIGH,
                    description=f"Delayed answer webhook for call {call_id}",
                )
            else:
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=answer_time,
                    payload=answer_payload,
                    priority=EventPriority.HIGH,
                    description=f"Answered webhook for call {call_id}",
                )
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=bridging_time,
                    payload=bridging_payload,
                    priority=EventPriority.HIGH,
                    description=f"Bridging webhook for call {call_id}",
                )
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=connected_time,
                    payload=connected_payload,
                    priority=EventPriority.HIGH,
                    description=f"Connected webhook for call {call_id}",
                )
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=completed_time,
                    payload=completion_payload,
                    priority=EventPriority.HIGH,
                    description=f"Completed webhook for call {call_id}",
                )

            self._total_webhooks_scheduled += 4

            # Check for Duplicate Webhook Injection
            if b_rng.random() < self.webhook_duplication_rate:
                # Schedule duplicate answer event 1 second later
                dup_time = answer_time + timedelta(seconds=1.0)
                self._event_queue.schedule(
                    event_type=EventType.WEBHOOK_DELIVERY,
                    timestamp=dup_time,
                    payload=dict(answer_payload),
                    priority=EventPriority.HIGH,
                    description=f"Duplicate answered webhook for call {call_id}",
                )
                self._total_webhooks_scheduled += 1

        else:
            # Call unanswered / busy / failed
            fail_time = ringing_time + timedelta(seconds=ring_duration)
            call_info["completed_at"] = fail_time
            fail_payload = {
                "provider_name": self._name,
                "provider_event_id": f"evt_fail_{uuid.uuid4().hex[:12]}",
                "provider_call_id": provider_call_id,
                "call_id": call_id,
                "event_type": "no_answer",
                "timestamp": fail_time.isoformat(),
            }
            self._event_queue.schedule(
                event_type=EventType.WEBHOOK_DELIVERY,
                timestamp=fail_time,
                payload=fail_payload,
                priority=EventPriority.HIGH,
                description=f"No-answer/failed webhook for call {call_id}",
            )
            self._total_webhooks_scheduled += 1

    async def cancel_call(self, request: Union[CancelCallRequest, str]) -> CancelCallResponse:
        """Request carrier cancellation of an in-flight call."""
        provider_call_id = request.provider_call_id if isinstance(request, CancelCallRequest) else request
        call_info = self._calls_by_provider_id.get(provider_call_id)
        if call_info:
            call_info["carrier_status"] = ProviderCallStatus.TERMINATED
        return CancelCallResponse(
            outcome=ProviderCancellationOutcome.CONFIRMED,
            provider_call_id=provider_call_id,
            latency_ms=10.0,
        )

    async def get_call_status(self, request: Union[CallStatusRequest, str]) -> CallStatusResponse:
        """Authoritative carrier status lookup for reconciliation."""
        provider_call_id = request.provider_call_id if isinstance(request, CallStatusRequest) else request
        call_info = self._calls_by_provider_id.get(provider_call_id)
        
        if not call_info:
            return CallStatusResponse(
                status=ProviderCallStatus.NOT_FOUND,
                provider_call_id=provider_call_id,
                details="Call not found on carrier switch",
                latency_ms=10.0,
            )

        now = self._clock.now()
        completed_at = call_info.get("completed_at")
        answered_at = call_info.get("answered_at")

        if completed_at and now >= completed_at:
            status = ProviderCallStatus.TERMINATED
        elif answered_at and now >= answered_at:
            status = ProviderCallStatus.ACTIVE
        else:
            status = ProviderCallStatus.RINGING

        return CallStatusResponse(
            status=status,
            provider_call_id=provider_call_id,
            details=f"Carrier call status: {status.value}",
            latency_ms=10.0,
        )

    def get_health_metrics(self) -> Dict[str, Any]:
        """Return operational telemetry."""
        total = self._total_requests
        errs = self._total_rejected + self._total_timeouts + self._total_unknowns
        err_rate = (errs / total) if total > 0 else 0.0
        return {
            "name": self._name,
            "total_requests": total,
            "accepted": self._total_accepted,
            "rejected": self._total_rejected,
            "timeouts": self._total_timeouts,
            "unknowns": self._total_unknowns,
            "error_rate": err_rate,
            "webhooks_scheduled": self._total_webhooks_scheduled,
        }

    def verify_webhook_signature(self, raw_payload: bytes, headers: Dict[str, str]) -> bool:
        """Constant-time webhook signature verification."""
        sig = headers.get("x-provider-signature") or headers.get("X-Provider-Signature")
        if not sig:
            return True  # Permissive in simulation unless signature explicitly asserted
        expected = hmac.new(self.webhook_secret.encode("utf-8"), raw_payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)
