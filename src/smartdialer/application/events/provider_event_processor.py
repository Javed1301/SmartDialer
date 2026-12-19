"""Provider Event Processor for normalized, monotonic, and idempotent webhook event ingestion."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import hashlib
import json
import logging
from typing import Optional, Dict, Any, Union, List, Tuple
import uuid

from sqlalchemy import select, update, or_, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.domain.enums import (
    AgentStatus,
    BorrowerStatus,
    CallStatus,
    ProviderEventStatus,
    TERMINAL_CALL_STATUSES,
)
from smartdialer.domain.models import Agent, Borrower, Campaign, CallRecord, ProviderEventRecord
from smartdialer.domain.state_machines.call_fsm import CallStateMachine, TransitionResult
from smartdialer.ml.feedback import record_call_outcome

logger = logging.getLogger(__name__)


EVENT_NAME_MAPPINGS: Dict[str, CallStatus] = {
    # Initiated
    "initiated": CallStatus.INITIATED,
    "call_initiated": CallStatus.INITIATED,
    "call.initiated": CallStatus.INITIATED,
    # Ringing
    "ringing": CallStatus.RINGING,
    "call_ringing": CallStatus.RINGING,
    "call.ringing": CallStatus.RINGING,
    "180_ringing": CallStatus.RINGING,
    "183_session_progress": CallStatus.RINGING,
    # Answered
    "answered": CallStatus.ANSWERED,
    "call_answered": CallStatus.ANSWERED,
    "call.answered": CallStatus.ANSWERED,
    "200_ok": CallStatus.ANSWERED,
    # Bridging
    "bridging": CallStatus.BRIDGING,
    "call_bridging": CallStatus.BRIDGING,
    "call.bridging": CallStatus.BRIDGING,
    # Connected
    "connected": CallStatus.CONNECTED,
    "call_connected": CallStatus.CONNECTED,
    "call.connected": CallStatus.CONNECTED,
    # Completed / Hangup
    "completed": CallStatus.COMPLETED,
    "call_completed": CallStatus.COMPLETED,
    "call.completed": CallStatus.COMPLETED,
    "hangup": CallStatus.COMPLETED,
    # Failed
    "failed": CallStatus.FAILED,
    "call_failed": CallStatus.FAILED,
    "call.failed": CallStatus.FAILED,
    "busy": CallStatus.FAILED,
    "no_answer": CallStatus.FAILED,
    "rejected": CallStatus.FAILED,
    # Cancelled
    "cancelled": CallStatus.CANCELLED,
    "call_cancelled": CallStatus.CANCELLED,
    "call.cancelled": CallStatus.CANCELLED,
}


@dataclass(frozen=True)
class EventProcessingResult:
    """Outcome of processing an inbound telecom provider event."""
    provider_name: str
    provider_event_id: str
    event_type: str
    status: ProviderEventStatus
    outcome: str
    applied: bool
    event_id: Optional[int] = None
    call_id: Optional[int] = None
    previous_call_status: Optional[str] = None
    new_call_status: Optional[str] = None
    message: str = ""


class ProviderEventProcessor:
    """
    Application service that normalizes, deduplicates, and monotonically transitions
    call lifecycle state based on inbound carrier webhook events.

    Invariants:
    1. Database-enforced idempotency via unique index on (provider_name, provider_event_id).
    2. Monotonic event ordering: older events never regress call status.
    3. Terminal state immutability: terminal states (COMPLETED, FAILED, CANCELLED) cannot be changed.
    4. Out-of-order COMPLETED before ANSWERED:
       - If call was never answered and talk_time <= 0 or absent, classified as FAILED (terminated before connection)
         rather than fabricating successful conversation.
       - If talk_time > 0, preserved as COMPLETED with answered_at recorded.
       - Delayed ANSWERED events arriving for completed calls are intercepted by terminal immutability.
    5. Conflicting event identity payloads: detected as PAYLOAD_CONFLICT and rejected.
    6. Atomic transaction boundaries: event record, call transition, and associated agent/borrower
       state commit together.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    @classmethod
    def normalize_event_type(cls, raw_type: str) -> Optional[CallStatus]:
        """Normalize carrier-specific event strings to CallStatus enum."""
        if not raw_type:
            return None
        cleaned = raw_type.strip().lower()
        if cleaned in EVENT_NAME_MAPPINGS:
            return EVENT_NAME_MAPPINGS[cleaned]
        try:
            return CallStatus(raw_type.strip().upper())
        except ValueError:
            return None

    @classmethod
    def compute_event_identity(
        cls,
        provider_name: str,
        provider_event_id: Optional[str] = None,
        provider_call_id: Optional[str] = None,
        event_type: Optional[str] = None,
        sequence_number: Optional[int] = None,
        provider_timestamp: Optional[datetime] = None,
        raw_payload_str: Optional[str] = None,
    ) -> str:
        """
        Derive stable provider event identity.
        If provider supplies a stable provider_event_id, use it directly.
        Otherwise, compute a deterministic fallback identity based on call_id, event_type,
        sequence_number, normalized epoch timestamp, and payload content.

        Conservative Ambiguity Policy:
        1. When sequence_number or timestamp is present, use canonical temporal/sequence coordinates.
        2. When both sequence_number and timestamp are absent, incorporate a payload content digest
           so distinct events with differing details on the same call are NOT collapsed.
        3. Truly identical duplicate payloads lacking all metadata produce identical fallback tokens,
           ensuring database unique constraint (provider_name, provider_event_id) conservatively
           deduplicates them to prevent repeated state machine mutations.
        """
        if provider_event_id and provider_event_id.strip():
            return provider_event_id.strip()

        # Conservative fallback identity calculation
        ts_str = str(int(provider_timestamp.timestamp())) if provider_timestamp else ""
        seq_str = str(sequence_number) if sequence_number is not None else ""
        call_str = provider_call_id or ""
        type_str = str(event_type).strip().lower() if event_type else ""

        # Differentiate distinct payloads when sequence and timestamp are absent
        payload_digest = ""
        if not seq_str and not ts_str and raw_payload_str:
            payload_digest = hashlib.sha256(raw_payload_str.encode("utf-8")).hexdigest()[:16]

        fallback_seed = f"{provider_name}:{call_str}:{type_str}:{seq_str}:{ts_str}:{payload_digest}"
        digest = hashlib.sha256(fallback_seed.encode("utf-8")).hexdigest()[:24]
        return f"gen_{digest}"

    async def ingest_and_process(
        self,
        provider_name: str,
        payload: Dict[str, Any],
        raw_payload_str: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> EventProcessingResult:
        """
        Atomically persist and apply an inbound carrier event.
        Returns EventProcessingResult indicating applied, duplicate, or conflict status.
        """
        current_time = now or datetime.now(timezone.utc)

        # 1. Extract event metadata
        raw_event_id = payload.get("event_id") or payload.get("provider_event_id") or payload.get("id")
        provider_call_id = payload.get("provider_call_id") or payload.get("call_sid") or payload.get("call_id")
        if isinstance(provider_call_id, int):
            internal_call_id_hint: Optional[int] = provider_call_id
            provider_call_id = str(provider_call_id)
        else:
            internal_call_id_hint = payload.get("internal_call_id")

        raw_event_type = payload.get("event_type") or payload.get("type") or payload.get("status") or ""
        sequence_number = payload.get("sequence_number") or payload.get("seq")
        if sequence_number is not None:
            try:
                sequence_number = int(sequence_number)
            except (ValueError, TypeError):
                sequence_number = None

        provider_ts_raw = payload.get("timestamp") or payload.get("provider_timestamp")
        provider_timestamp: Optional[datetime] = None
        if provider_ts_raw:
            if isinstance(provider_ts_raw, (int, float)):
                try:
                    provider_timestamp = datetime.fromtimestamp(provider_ts_raw, tz=timezone.utc)
                except Exception:
                    pass
            elif isinstance(provider_ts_raw, str):
                try:
                    provider_timestamp = datetime.fromisoformat(provider_ts_raw)
                    if provider_timestamp.tzinfo is None:
                        provider_timestamp = provider_timestamp.replace(tzinfo=timezone.utc)
                except Exception:
                    pass

        stable_event_id = self.compute_event_identity(
            provider_name=provider_name,
            provider_event_id=str(raw_event_id) if raw_event_id else None,
            provider_call_id=str(provider_call_id) if provider_call_id else None,
            event_type=str(raw_event_type),
            sequence_number=sequence_number,
            provider_timestamp=provider_timestamp,
            raw_payload_str=raw_payload_str,
        )

        # 2. Database transaction: persist event record with unique constraint protection
        async with self.session_factory() as session:
            try:
                event_record = ProviderEventRecord(
                    provider_name=provider_name,
                    provider_event_id=stable_event_id,
                    provider_call_id=str(provider_call_id) if provider_call_id else None,
                    call_id=internal_call_id_hint if isinstance(internal_call_id_hint, int) else None,
                    event_type=str(raw_event_type),
                    sequence_number=sequence_number,
                    provider_timestamp=provider_timestamp,
                    payload=raw_payload_str or json.dumps(payload),
                    status=ProviderEventStatus.PENDING.value,
                    received_at=current_time,
                )
                session.add(event_record)
                await session.flush()
            except IntegrityError:
                # Database unique constraint violation: Duplicate event identity
                await session.rollback()
                async with self.session_factory() as read_session:
                    existing = (
                        await read_session.execute(
                            select(ProviderEventRecord).where(
                                ProviderEventRecord.provider_name == provider_name,
                                ProviderEventRecord.provider_event_id == stable_event_id,
                            )
                        )
                    ).scalar_one_or_none()

                    if existing:
                        incoming_norm = str(raw_event_type).strip().lower()
                        existing_norm = existing.event_type.strip().lower()
                        if incoming_norm != existing_norm:
                            logger.warning(
                                "Event ID collision with conflicting event type: %s (existing='%s', incoming='%s')",
                                stable_event_id, existing.event_type, raw_event_type
                            )
                            return EventProcessingResult(
                                event_id=existing.id,
                                provider_name=provider_name,
                                provider_event_id=stable_event_id,
                                event_type=str(raw_event_type),
                                status=ProviderEventStatus.DUPLICATE,
                                outcome="PAYLOAD_CONFLICT",
                                applied=False,
                                call_id=existing.call_id,
                                message=f"Conflicting payload: event {stable_event_id} already registered as '{existing.event_type}', conflicting with incoming '{raw_event_type}'.",
                            )

                    return EventProcessingResult(
                        event_id=existing.id if existing else None,
                        provider_name=provider_name,
                        provider_event_id=stable_event_id,
                        event_type=str(raw_event_type),
                        status=ProviderEventStatus.DUPLICATE,
                        outcome="DUPLICATE_DELIVERY",
                        applied=False,
                        call_id=existing.call_id if existing else None,
                        message="Duplicate event previously persisted; duplicate processing suppressed.",
                    )

            # 3. Process the transition within the active transaction
            return await self._process_event_in_session(
                session=session,
                event_record=event_record,
                provider_name=provider_name,
                stable_event_id=stable_event_id,
                provider_call_id=provider_call_id,
                internal_call_id_hint=internal_call_id_hint,
                raw_event_type=raw_event_type,
                payload=payload,
                current_time=current_time,
            )

    async def _process_event_in_session(
        self,
        session: AsyncSession,
        event_record: ProviderEventRecord,
        provider_name: str,
        stable_event_id: str,
        provider_call_id: Optional[str],
        internal_call_id_hint: Optional[int],
        raw_event_type: Any,
        payload: Dict[str, Any],
        current_time: datetime,
        expected_generation: Optional[int] = None,
        expected_worker_id: Optional[str] = None,
    ) -> EventProcessingResult:
        """Resolve CallRecord, normalize semantics, execute FSM transition, and update entities."""
        record_id = event_record.id
        # 1. Resolve CallRecord
        call: Optional[CallRecord] = None
        if internal_call_id_hint and isinstance(internal_call_id_hint, int):
            call = (
                await session.execute(
                    select(CallRecord).where(CallRecord.id == internal_call_id_hint)
                )
            ).scalar_one_or_none()

        if not call and provider_call_id:
            call = (
                await session.execute(
                    select(CallRecord).where(CallRecord.provider_call_id == str(provider_call_id))
                )
            ).scalar_one_or_none()

        if not call and payload.get("idempotency_key"):
            call = (
                await session.execute(
                    select(CallRecord).where(CallRecord.idempotency_key == str(payload["idempotency_key"]))
                )
            ).scalar_one_or_none()

        if not call:
            event_record.status = ProviderEventStatus.IGNORED.value
            event_record.processing_outcome = "CALL_NOT_FOUND"
            event_record.error_message = f"No call found matching provider_call_id={provider_call_id}"
            event_record.processed_at = current_time
            if expected_generation is not None:
                await session.execute(
                    update(ProviderEventRecord)
                    .where(
                        ProviderEventRecord.id == event_record.id,
                        ProviderEventRecord.claim_generation == expected_generation,
                    )
                    .values(
                        status=ProviderEventStatus.IGNORED.value,
                        processing_outcome="CALL_NOT_FOUND",
                        error_message=event_record.error_message,
                        processed_at=current_time,
                        locked_by=None,
                        locked_until=None,
                    )
                )
            await session.commit()
            return EventProcessingResult(
                event_id=event_record.id,
                provider_name=provider_name,
                provider_event_id=stable_event_id,
                event_type=str(raw_event_type),
                status=ProviderEventStatus.IGNORED,
                outcome="CALL_NOT_FOUND",
                applied=False,
                message="Call could not be resolved from event identifiers.",
            )

        event_record.call_id = call.id

        # 2. Normalize target status
        target_status = self.normalize_event_type(str(raw_event_type))
        failure_reason = payload.get("failure_reason") or payload.get("reason") or payload.get("error_message")

        if not target_status:
            event_record.status = ProviderEventStatus.IGNORED.value
            event_record.processing_outcome = "UNSUPPORTED_EVENT_TYPE"
            event_record.error_message = f"Unsupported or unrecognized event type: {raw_event_type}"
            event_record.processed_at = current_time
            if expected_generation is not None:
                await session.execute(
                    update(ProviderEventRecord)
                    .where(
                        ProviderEventRecord.id == event_record.id,
                        ProviderEventRecord.claim_generation == expected_generation,
                    )
                    .values(
                        status=ProviderEventStatus.IGNORED.value,
                        processing_outcome="UNSUPPORTED_EVENT_TYPE",
                        error_message=event_record.error_message,
                        processed_at=current_time,
                        locked_by=None,
                        locked_until=None,
                    )
                )
            await session.commit()
            return EventProcessingResult(
                event_id=event_record.id,
                provider_name=provider_name,
                provider_event_id=stable_event_id,
                event_type=str(raw_event_type),
                status=ProviderEventStatus.IGNORED,
                outcome="UNSUPPORTED_EVENT_TYPE",
                applied=False,
                call_id=call.id,
                message=f"Event type '{raw_event_type}' is not recognized.",
            )

        # 3. SEMANTIC CLASSIFICATION OF COMPLETION EVENTS:
        # Distinguish successfully connected calls from calls terminated before connection.
        was_previously_answered = (
            call.answered_at is not None
            or call.status in {CallStatus.ANSWERED.value, CallStatus.BRIDGING.value, CallStatus.CONNECTED.value}
        )
        talk_time_raw = None
        for k in ("talk_time", "talk_time_seconds", "duration", "duration_seconds"):
            if k in payload and payload[k] is not None:
                talk_time_raw = payload[k]
                break
        talk_time_sec: Optional[float] = None
        if talk_time_raw is not None:
            try:
                talk_time_sec = float(talk_time_raw)
            except (ValueError, TypeError):
                talk_time_sec = None

        disposition_upper = str(payload.get("disposition") or "").strip().upper()
        sip_status = payload.get("sip_status") or payload.get("status_code")

        has_connected_evidence = (
            was_previously_answered
            or (talk_time_sec is not None and talk_time_sec > 0)
            or payload.get("connected") is True
            or payload.get("answered") is True
            or sip_status == 200
            or disposition_upper in {"ANSWERED", "CONNECTED"}
        )

        has_explicit_pre_connection_evidence = (
            (talk_time_sec == 0 and not was_previously_answered)
            or disposition_upper in {"BUSY", "NO_ANSWER", "FAILED", "REJECTED", "CANCELLED", "USER_BUSY"}
            or sip_status in {480, 486, 487, 603}
            or (failure_reason and str(failure_reason).upper() in {"BUSY", "NO_ANSWER", "REJECTED", "CALL_REJECTED", "ORIGINATOR_CANCEL", "CALL_TERMINATED_BEFORE_CONNECTION"})
        )

        if target_status == CallStatus.COMPLETED:
            if has_connected_evidence and not (failure_reason and not was_previously_answered):
                # Carrier confirmed connected termination
                if not call.answered_at:
                    call.answered_at = current_time - timedelta(seconds=talk_time_sec or 1.0)
                target_status = CallStatus.COMPLETED
            elif has_explicit_pre_connection_evidence:
                # Explicit pre-connection termination
                if call.status == CallStatus.CANCEL_REQUESTED.value:
                    target_status = CallStatus.CANCELLED
                else:
                    target_status = CallStatus.FAILED
                failure_reason = failure_reason or "CALL_TERMINATED_BEFORE_CONNECTION"
            else:
                # Ambiguous completion: missing duration and no explicit failure reason.
                # Must be quarantined and sent for reconciliation rather than fabricating success or failure.
                if call.status == CallStatus.CANCEL_REQUESTED.value:
                    target_status = CallStatus.CANCEL_REQUESTED
                else:
                    target_status = CallStatus.RECONCILIATION_REQUIRED
                failure_reason = "AMBIGUOUS_COMPLETION_WITHOUT_ANSWER"

        # Check for delayed ANSWERED event arriving after earlier ambiguous termination or reconciliation
        if target_status == CallStatus.ANSWERED and call.status in {CallStatus.FAILED.value, CallStatus.RECONCILIATION_REQUIRED.value}:
            answered_has_evidence = (
                (talk_time_sec is not None and talk_time_sec > 0)
                or payload.get("connected") is True
                or payload.get("answered") is True
                or sip_status == 200
                or payload.get("answered_at") is not None
            )
            if (
                call.status == CallStatus.RECONCILIATION_REQUIRED.value
                or call.failure_reason in {"AMBIGUOUS_COMPLETION_WITHOUT_ANSWER", "CALL_TERMINATED_BEFORE_CONNECTION"}
            ):
                if answered_has_evidence:
                    # Contradictory connection evidence received after an earlier ambiguous failure!
                    # Do NOT silently discard: escalate for authoritative reconciliation.
                    prev_st = call.status
                    call.status = CallStatus.RECONCILIATION_ESCALATED.value
                    call.failure_reason = "CONTRADICTORY_ANSWERED_EVIDENCE_AFTER_AMBIGUOUS_COMPLETION"
                    call.answered_at = current_time
                    call.version += 1

                    if call.agent_id:
                        await session.execute(
                            update(Agent).where(Agent.id == call.agent_id).values(status=AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value)
                        )
                    if call.borrower_id:
                        await session.execute(
                            update(Borrower).where(Borrower.id == call.borrower_id).values(status=BorrowerStatus.UNDER_RECONCILIATION.value)
                        )

                    if expected_generation is not None:
                        await session.execute(
                            update(ProviderEventRecord)
                            .where(
                                ProviderEventRecord.id == event_record.id,
                                ProviderEventRecord.claim_generation == expected_generation,
                            )
                            .values(
                                status=ProviderEventStatus.PROCESSED.value,
                                processing_outcome="CONTRADICTORY_EVIDENCE_ESCALATED",
                                processed_at=current_time,
                                locked_by=None,
                                locked_until=None,
                            )
                        )
                    else:
                        event_record.status = ProviderEventStatus.PROCESSED.value
                        event_record.processing_outcome = "CONTRADICTORY_EVIDENCE_ESCALATED"
                        event_record.processed_at = current_time

                    await session.commit()
                    return EventProcessingResult(
                        event_id=event_record.id,
                        provider_name=provider_name,
                        provider_event_id=stable_event_id,
                        event_type=str(raw_event_type),
                        status=ProviderEventStatus.PROCESSED,
                        outcome="CONTRADICTORY_EVIDENCE_ESCALATED",
                        applied=True,
                        call_id=call.id,
                        previous_call_status=prev_st,
                        new_call_status=CallStatus.RECONCILIATION_ESCALATED.value,
                        message="Contradictory ANSWERED evidence escalated call to RECONCILIATION_ESCALATED.",
                    )

        # 4. Apply transition via CallStateMachine with monotonic rank & terminal protections
        prev_status = call.status
        transition_result: TransitionResult = CallStateMachine.process_event(
            call=call,
            event_status=target_status,
            failure_reason=failure_reason,
        )

        # 5. Handle Transition Outcome
        if transition_result.applied:
            # Update timestamps
            if target_status == CallStatus.INITIATED and not call.initiated_at:
                call.initiated_at = current_time
            elif target_status == CallStatus.RINGING and not call.initiated_at:
                call.initiated_at = current_time
            elif target_status in {CallStatus.ANSWERED, CallStatus.BRIDGING, CallStatus.CONNECTED}:
                if not call.answered_at:
                    call.answered_at = current_time

            if target_status in TERMINAL_CALL_STATUSES:
                call.completed_at = current_time
                was_answered = call.answered_at is not None or target_status == CallStatus.COMPLETED
                await record_call_outcome(
                    session=session,
                    call_id=call.id,
                    answered=was_answered,
                    now=current_time,
                )

            # Update associated Agent and Borrower entities
            await self._update_associated_entities(
                session=session,
                call=call,
                target_status=target_status,
                current_time=current_time,
            )

            call.version += 1
            event_record.status = ProviderEventStatus.PROCESSED.value
            event_record.processing_outcome = "APPLIED"
            event_record.processed_at = current_time

            if expected_generation is not None:
                upd_ev = await session.execute(
                    update(ProviderEventRecord)
                    .where(
                        ProviderEventRecord.id == event_record.id,
                        ProviderEventRecord.claim_generation == expected_generation,
                    )
                    .values(
                        status=ProviderEventStatus.PROCESSED.value,
                        processing_outcome="APPLIED",
                        processed_at=current_time,
                        locked_by=None,
                        locked_until=None,
                    )
                )
                if upd_ev.rowcount == 0:
                    call_id_val = call.id
                    await session.rollback()
                    return EventProcessingResult(
                        event_id=record_id,
                        provider_name=provider_name,
                        provider_event_id=stable_event_id,
                        event_type=str(raw_event_type),
                        status=ProviderEventStatus.FAILED,
                        outcome="STALE_PROCESSING_CLAIM_DISCARDED",
                        applied=False,
                        call_id=call_id_val,
                        message="Stale processing worker write was discarded due to expired claim.",
                    )

            await session.commit()
            return EventProcessingResult(
                event_id=event_record.id,
                provider_name=provider_name,
                provider_event_id=stable_event_id,
                event_type=str(raw_event_type),
                status=ProviderEventStatus.PROCESSED,
                outcome="APPLIED",
                applied=True,
                call_id=call.id,
                previous_call_status=prev_status,
                new_call_status=call.status,
                message=transition_result.reason,
            )

        else:
            # Event was not applied (duplicate, out of order, terminal, or illegal)
            if transition_result.is_duplicate:
                event_record.status = ProviderEventStatus.DUPLICATE.value
                outcome_str = "DUPLICATE_EVENT"
            elif transition_result.is_out_of_order:
                event_record.status = ProviderEventStatus.IGNORED.value
                outcome_str = "OUT_OF_ORDER"
            elif transition_result.is_terminal:
                event_record.status = ProviderEventStatus.IGNORED.value
                outcome_str = "TERMINAL_IMMUTABLE"
            else:
                event_record.status = ProviderEventStatus.FAILED.value
                outcome_str = "ILLEGAL_TRANSITION"

            event_record.processing_outcome = outcome_str
            event_record.error_message = transition_result.reason
            event_record.processed_at = current_time

            if expected_generation is not None:
                upd_ev = await session.execute(
                    update(ProviderEventRecord)
                    .where(
                        ProviderEventRecord.id == event_record.id,
                        ProviderEventRecord.claim_generation == expected_generation,
                    )
                    .values(
                        status=event_record.status,
                        processing_outcome=outcome_str,
                        processed_at=current_time,
                        error_message=transition_result.reason,
                        locked_by=None,
                        locked_until=None,
                    )
                )
                if upd_ev.rowcount == 0:
                    call_id_val = call.id
                    await session.rollback()
                    return EventProcessingResult(
                        event_id=record_id,
                        provider_name=provider_name,
                        provider_event_id=stable_event_id,
                        event_type=str(raw_event_type),
                        status=ProviderEventStatus.FAILED,
                        outcome="STALE_PROCESSING_CLAIM_DISCARDED",
                        applied=False,
                        call_id=call_id_val,
                        message="Stale processing worker write was discarded due to expired claim.",
                    )

            await session.commit()
            return EventProcessingResult(
                event_id=event_record.id,
                provider_name=provider_name,
                provider_event_id=stable_event_id,
                event_type=str(raw_event_type),
                status=ProviderEventStatus(event_record.status),
                outcome=outcome_str,
                applied=False,
                call_id=call.id,
                previous_call_status=prev_status,
                new_call_status=call.status,
                message=transition_result.reason,
            )
            event_record.processed_at = current_time

            await session.commit()
            return EventProcessingResult(
                event_id=event_record.id,
                provider_name=provider_name,
                provider_event_id=stable_event_id,
                event_type=str(raw_event_type),
                status=ProviderEventStatus(event_record.status),
                outcome=outcome_str,
                applied=False,
                call_id=call.id,
                previous_call_status=prev_status,
                new_call_status=call.status,
                message=transition_result.reason,
            )

    async def _update_associated_entities(
        self,
        session: AsyncSession,
        call: CallRecord,
        target_status: CallStatus,
        current_time: datetime,
    ) -> None:
        """Update associated Agent and Borrower states in accordance with call transitions."""
        campaign = (
            await session.execute(
                select(Campaign).where(Campaign.id == call.campaign_id)
            )
        ).scalar_one_or_none()

        # Update Agent
        if call.agent_id:
            agent = (
                await session.execute(
                    select(Agent).where(Agent.id == call.agent_id)
                )
            ).scalar_one_or_none()

            if agent:
                if target_status == CallStatus.CONNECTED:
                    if agent.status in {AgentStatus.BRIDGING.value, AgentStatus.DIALING.value, AgentStatus.RESERVED.value}:
                        agent.status = AgentStatus.CONNECTED.value
                        agent.version += 1
                elif target_status in {CallStatus.COMPLETED, CallStatus.FAILED, CallStatus.CANCELLED}:
                    if agent.status == AgentStatus.CONNECTED.value:
                        agent.status = AgentStatus.WRAP_UP.value
                        agent.current_call_id = None
                        agent.version += 1
                    elif agent.status in {
                        AgentStatus.DIALING.value,
                        AgentStatus.BRIDGING.value,
                        AgentStatus.RESERVED.value,
                        AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value,
                    }:
                        # Authoritative call termination releases agent cleanly
                        agent.status = AgentStatus.AVAILABLE.value
                        agent.current_call_id = None
                        agent.reserved_until = None
                        agent.bridge_lease_expires_at = None
                        agent.version += 1
                elif target_status in {CallStatus.RECONCILIATION_REQUIRED, CallStatus.RECONCILIATION_ESCALATED}:
                    agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
                    agent.version += 1

        # Update Borrower
        if call.borrower_id:
            borrower = (
                await session.execute(
                    select(Borrower).where(Borrower.id == call.borrower_id)
                )
            ).scalar_one_or_none()

            if borrower:
                if target_status == CallStatus.CONNECTED:
                    borrower.status = BorrowerStatus.CONNECTED.value
                    borrower.version += 1
                elif target_status == CallStatus.COMPLETED:
                    # True connected call completed
                    borrower.status = BorrowerStatus.COMPLETED.value
                    borrower.reserved_until = None
                    borrower.version += 1
                elif target_status in {CallStatus.FAILED, CallStatus.CANCELLED}:
                    # Call terminated before connection or call failed
                    borrower.attempt_count += 1
                    borrower.last_attempt_at = current_time
                    borrower.reserved_until = None

                    max_attempts = campaign.max_attempts_per_borrower if campaign else 3
                    if borrower.attempt_count >= max_attempts:
                        borrower.status = BorrowerStatus.FAILED.value
                    else:
                        borrower.status = BorrowerStatus.PENDING.value
                        cooldown_sec = campaign.cooldown_period_seconds if campaign else 3600
                        borrower.cooldown_until = current_time + timedelta(seconds=cooldown_sec)
                    borrower.version += 1
                elif target_status in {CallStatus.RECONCILIATION_REQUIRED, CallStatus.RECONCILIATION_ESCALATED}:
                    borrower.status = BorrowerStatus.UNDER_RECONCILIATION.value
                    borrower.reserved_until = None
                    borrower.version += 1

    async def process_all_pending_events(
        self,
        worker_id: Optional[str] = None,
        lease_seconds: float = 30.0,
        batch_size: int = 50,
        now: Optional[datetime] = None,
    ) -> List[EventProcessingResult]:
        """
        Sweep and process pending events left unprocessed due to worker crash or restart.
        Reclaims stale PROCESSING events whose lease has expired using generation tokens.
        """
        current_time = now or datetime.now(timezone.utc)
        results: List[EventProcessingResult] = []
        claimed_worker_id = worker_id or f"proc_{uuid.uuid4().hex[:8]}"

        # Claim pending or stale PROCESSING events atomically
        claimed_items: List[Tuple[int, int]] = []  # (event_id, claimed_generation)
        async with self.session_factory() as session:
            stmt = (
                select(ProviderEventRecord)
                .where(
                    or_(
                        ProviderEventRecord.status == ProviderEventStatus.PENDING.value,
                        and_(
                            ProviderEventRecord.status == "PROCESSING",
                            or_(
                                ProviderEventRecord.locked_until.is_(None),
                                ProviderEventRecord.locked_until < current_time,
                            ),
                        ),
                    )
                )
                .order_by(ProviderEventRecord.id.asc())
                .limit(batch_size)
            )
            candidate_events = (await session.execute(stmt)).scalars().all()

            for ev in candidate_events:
                next_gen = (ev.claim_generation or 0) + 1
                claim_res = await session.execute(
                    update(ProviderEventRecord)
                    .where(
                        ProviderEventRecord.id == ev.id,
                        ProviderEventRecord.claim_generation == ev.claim_generation,
                        or_(
                            ProviderEventRecord.status == ProviderEventStatus.PENDING.value,
                            and_(
                                ProviderEventRecord.status == "PROCESSING",
                                or_(
                                    ProviderEventRecord.locked_until.is_(None),
                                    ProviderEventRecord.locked_until < current_time,
                                ),
                            ),
                        ),
                    )
                    .values(
                        status="PROCESSING",
                        locked_by=claimed_worker_id,
                        locked_until=current_time + timedelta(seconds=lease_seconds),
                        claim_generation=next_gen,
                    )
                    .execution_options(synchronize_session=False)
                )
                if claim_res.rowcount > 0:
                    claimed_items.append((ev.id, next_gen))

            await session.commit()

        # Process claimed events
        for event_id, claimed_gen in claimed_items:
            rec_in_session: Optional[ProviderEventRecord] = None
            try:
                async with self.session_factory() as session:
                    rec_in_session = (
                        await session.execute(
                            select(ProviderEventRecord).where(ProviderEventRecord.id == event_id)
                        )
                    ).scalar_one_or_none()
                    if not rec_in_session:
                        continue

                    try:
                        payload = json.loads(rec_in_session.payload) if rec_in_session.payload else {}
                    except Exception:
                        payload = {}

                    res = await self._process_event_in_session(
                        session=session,
                        event_record=rec_in_session,
                        provider_name=rec_in_session.provider_name,
                        stable_event_id=rec_in_session.provider_event_id,
                        provider_call_id=rec_in_session.provider_call_id,
                        internal_call_id_hint=rec_in_session.call_id,
                        raw_event_type=rec_in_session.event_type,
                        payload=payload,
                        current_time=current_time,
                        expected_generation=claimed_gen,
                        expected_worker_id=claimed_worker_id,
                    )
                    results.append(res)
            except Exception as exc:
                logger.error("Failed processing pending event %s: %s", event_id, exc, exc_info=True)
                # Quarantine poisoned event so it does not block the sweep or subsequent events
                try:
                    async with self.session_factory() as err_session:
                        await err_session.execute(
                            update(ProviderEventRecord)
                            .where(
                                ProviderEventRecord.id == event_id,
                                ProviderEventRecord.claim_generation == claimed_gen,
                            )
                            .values(
                                status=ProviderEventStatus.FAILED.value,
                                processing_outcome="POISONED_EVENT_EXCEPTION",
                                error_message=str(exc)[:500],
                                processed_at=current_time,
                                locked_by=None,
                                locked_until=None,
                            )
                        )
                        await err_session.commit()
                except Exception as db_err:
                    logger.error("Could not record poisoned event failure to DB: %s", db_err)

                results.append(
                    EventProcessingResult(
                        event_id=event_id,
                        provider_name=rec_in_session.provider_name if rec_in_session else "unknown",
                        provider_event_id=rec_in_session.provider_event_id if rec_in_session else str(event_id),
                        event_type=str(rec_in_session.event_type) if rec_in_session else "UNKNOWN",
                        status=ProviderEventStatus.FAILED,
                        outcome="POISONED_EVENT_EXCEPTION",
                        applied=False,
                        message=f"Event quarantined due to exception: {exc}",
                    )
                )

        return results
