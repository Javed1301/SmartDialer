"""Call Finite State Machine with explicit transition graphs, ordinal rank protection, and terminal state immutability."""
from dataclasses import dataclass
from typing import Dict, Set, Optional

from smartdialer.domain.enums import CallStatus, TERMINAL_CALL_STATUSES
from smartdialer.domain.exceptions import (
    InvalidStateTransitionError,
    TerminalStateError,
    OutOfOrderEventError,
)
from smartdialer.domain.models.call import CallRecord


@dataclass(frozen=True)
class TransitionResult:
    """Detailed outcome of attempting a state transition or applying an event."""
    success: bool
    previous_status: CallStatus
    new_status: CallStatus
    applied: bool
    is_duplicate: bool = False
    is_out_of_order: bool = False
    is_terminal: bool = False
    reason: str = ""


class CallStateMachine:
    """Finite State Machine governing outbound Call lifecycle and race condition protections."""

    # Ordinal progression rank to detect out-of-order carrier webhooks
    STATE_RANK: Dict[CallStatus, int] = {
        CallStatus.QUEUED: 0,
        CallStatus.RESERVED: 1,
        CallStatus.INITIATED: 2,
        CallStatus.SUBMISSION_UNKNOWN: 2,
        CallStatus.RECONCILIATION_REQUIRED: 2,
        CallStatus.RECONCILIATION_ESCALATED: 2,
        CallStatus.RINGING: 3,
        CallStatus.ANSWERED: 4,
        CallStatus.BRIDGING: 5,
        CallStatus.CONNECTED: 6,
        CallStatus.CANCEL_REQUESTED: 6,
        CallStatus.COMPLETED: 7,
        CallStatus.FAILED: 7,
        CallStatus.CANCELLED: 7,
    }

    TERMINAL_STATES: Set[CallStatus] = {
        CallStatus.COMPLETED,
        CallStatus.FAILED,
        CallStatus.CANCELLED,
    }

    # Explicit allowable transition graph (Authoritative)
    VALID_TRANSITIONS: Dict[CallStatus, Set[CallStatus]] = {
        CallStatus.QUEUED: {
            CallStatus.RESERVED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.CANCELLED,  # Pre-dispatch lead purge / campaign stop
        },
        CallStatus.RESERVED: {
            CallStatus.INITIATED,
            CallStatus.SUBMISSION_UNKNOWN,
            CallStatus.FAILED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.CANCELLED,  # Pre-dispatch worker crash sweep
        },
        CallStatus.SUBMISSION_UNKNOWN: {
            CallStatus.RECONCILIATION_REQUIRED,
            CallStatus.RINGING,
            CallStatus.ANSWERED,
            CallStatus.COMPLETED,
            CallStatus.FAILED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.CANCELLED,  # Confirmed absence post-quench
        },
        CallStatus.RECONCILIATION_REQUIRED: {
            CallStatus.RINGING,
            CallStatus.ANSWERED,
            CallStatus.COMPLETED,
            CallStatus.FAILED,
            CallStatus.RECONCILIATION_ESCALATED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.CANCELLED,  # Confirmed termination during reconciliation
        },
        CallStatus.RECONCILIATION_ESCALATED: {
            CallStatus.FAILED,
            CallStatus.COMPLETED,
            CallStatus.CANCELLED,  # Authoritative operator/carrier resolution
        },
        CallStatus.INITIATED: {
            CallStatus.RINGING,
            CallStatus.ANSWERED,  # Early 200 OK without 180 Ringing
            CallStatus.COMPLETED,  # Immediate borrower hangup
            CallStatus.FAILED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.RECONCILIATION_REQUIRED,  # Ambiguous carrier completion / timeout
        },
        CallStatus.RINGING: {
            CallStatus.ANSWERED,
            CallStatus.COMPLETED,
            CallStatus.FAILED,
            CallStatus.CANCEL_REQUESTED,
            CallStatus.RECONCILIATION_REQUIRED,  # Ambiguous carrier completion / timeout
        },
        CallStatus.ANSWERED: {
            CallStatus.BRIDGING,  # 5-point validation passed; atomic claim in progress
            CallStatus.CANCEL_REQUESTED,  # Zero-Orphan: agent unavailable/ineligible at bridge
            CallStatus.COMPLETED,  # Normal call completion / hangup after answer
            CallStatus.FAILED,  # Carrier media bridge failure
        },
        CallStatus.BRIDGING: {
            CallStatus.CONNECTED,  # Provider confirmed audio bridge complete
            CallStatus.CANCEL_REQUESTED,  # Worker abort / recovery sweep
            CallStatus.FAILED,  # Provider bridge failed
        },
        CallStatus.CANCEL_REQUESTED: {
            CallStatus.CANCELLED,  # Authoritative provider confirmation: call definitively terminated
            CallStatus.RECONCILIATION_REQUIRED,  # Cancellation timed out / carrier lookup pending
            CallStatus.COMPLETED,  # Provider reports borrower hung up before cancel took effect
            CallStatus.FAILED,  # Provider reports call failed / network error
        },
        CallStatus.CONNECTED: {
            CallStatus.COMPLETED,  # Normal call wrap-up / hangup
            CallStatus.FAILED,  # Mid-call audio drop
        },
        CallStatus.COMPLETED: set(),  # Terminal absorbing
        CallStatus.FAILED: set(),  # Terminal absorbing
        CallStatus.CANCELLED: set(),  # Terminal absorbing
    }

    @classmethod
    def is_terminal(cls, status: CallStatus) -> bool:
        """Return True if status is an absorbing terminal state."""
        return status in cls.TERMINAL_STATES

    @classmethod
    def can_transition(cls, from_status: CallStatus, to_status: CallStatus) -> bool:
        """Check if an explicit transition is permitted by the transition graph."""
        return to_status in cls.VALID_TRANSITIONS.get(from_status, set())

    @classmethod
    def validate_transition(
        cls,
        current_status: CallStatus,
        target_status: CallStatus,
        call_id: Optional[int] = None,
    ) -> None:
        """Validate whether current_status can transition to target_status, raising specific errors."""
        entity_name = f"Call(id={call_id})" if call_id is not None else "Call"

        # 1. Terminal state immutability check
        if cls.is_terminal(current_status):
            raise TerminalStateError(
                entity=entity_name,
                terminal_state=current_status.value,
                attempted_state=target_status.value,
            )

        # 2. Authoritative Transition Graph check
        if not cls.can_transition(current_status, target_status):
            # Check if this is an out-of-order event regression
            current_rank = cls.STATE_RANK[current_status]
            target_rank = cls.STATE_RANK[target_status]
            if target_rank < current_rank:
                raise OutOfOrderEventError(
                    call_id=call_id or 0,
                    current_status=current_status.value,
                    event_status=target_status.value,
                    current_rank=current_rank,
                    event_rank=target_rank,
                )
            raise InvalidStateTransitionError(
                entity=entity_name,
                current_state=current_status.value,
                attempted_state=target_status.value,
                reason=f"Transition {current_status.value} -> {target_status.value} not allowed.",
            )

    @classmethod
    def process_event(
        cls,
        call: CallRecord,
        event_status: CallStatus,
        failure_reason: Optional[str] = None,
    ) -> TransitionResult:
        """
        Process an incoming lifecycle event idempotently with authoritative graph checking,
        monotonic rank protection, and terminal state immutability.
        """
        current_status = CallStatus(call.status)

        # 1. Terminal State Immutability
        # Once confirmed terminal, NO event (including late ANSWERED) can resurrect the call.
        if cls.is_terminal(current_status):
            is_dup = (current_status == event_status)
            return TransitionResult(
                success=True,
                previous_status=current_status,
                new_status=current_status,
                applied=False,
                is_duplicate=is_dup,
                is_terminal=True,
                reason=f"Call is in confirmed terminal status {current_status.value}. Event ignored.",
            )

        # 2. Duplicate Event Protection
        if current_status == event_status:
            return TransitionResult(
                success=True,
                previous_status=current_status,
                new_status=current_status,
                applied=False,
                is_duplicate=True,
                reason=f"Duplicate event {event_status.value}. Already in target status.",
            )

        # Special duplicate case: duplicate ANSWERED webhook arrives when call is already BRIDGING or CONNECTED
        if event_status == CallStatus.ANSWERED and current_status in {CallStatus.BRIDGING, CallStatus.CONNECTED}:
            return TransitionResult(
                success=True,
                previous_status=current_status,
                new_status=current_status,
                applied=False,
                is_duplicate=True,
                reason=f"Duplicate ANSWERED event while call is {current_status.value}. Ignored.",
            )

        # 3. Authoritative Graph Transition Check
        if cls.can_transition(current_status, event_status):
            call.status = event_status.value
            if failure_reason:
                call.failure_reason = failure_reason
            return TransitionResult(
                success=True,
                previous_status=current_status,
                new_status=event_status,
                applied=True,
                reason="Transition successfully applied per authoritative transition graph.",
            )

        # 4. Out-of-Order Monotonic Rank Check
        current_rank = cls.STATE_RANK[current_status]
        event_rank = cls.STATE_RANK[event_status]
        if not cls.is_terminal(event_status) and event_rank < current_rank:
            return TransitionResult(
                success=True,
                previous_status=current_status,
                new_status=current_status,
                applied=False,
                is_out_of_order=True,
                reason=(
                    f"Out-of-order event {event_status.value} (rank {event_rank}) arrived "
                    f"for call in {current_status.value} (rank {current_rank}). Event discarded."
                ),
            )

        # 5. Non-permitted transition
        return TransitionResult(
            success=False,
            previous_status=current_status,
            new_status=current_status,
            applied=False,
            reason=f"Illegal transition: {current_status.value} -> {event_status.value} not allowed.",
        )

    @classmethod
    def transition(
        cls,
        call: CallRecord,
        target_status: CallStatus,
        failure_reason: Optional[str] = None,
    ) -> CallStatus:
        """
        Execute validated state transition on Call entity in-memory.
        Raises exception if transition is illegal or violates terminal/rank invariants.
        """
        current_status = CallStatus(call.status)
        cls.validate_transition(current_status, target_status, call_id=call.id)
        call.status = target_status.value
        if failure_reason:
            call.failure_reason = failure_reason
        return target_status
