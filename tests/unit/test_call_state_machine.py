"""Unit tests for Call Finite State Machine (CallStateMachine) enforcing strict safety invariants."""
import pytest

from smartdialer.domain.enums import CallStatus
from smartdialer.domain.exceptions import (
    InvalidStateTransitionError,
    TerminalStateError,
    OutOfOrderEventError,
)
from smartdialer.domain.models.call import CallRecord
from smartdialer.domain.state_machines.call_fsm import CallStateMachine, TransitionResult


def test_call_valid_lifecycle_transitions():
    call = CallRecord(id=1, campaign_id=1, borrower_id=1, status=CallStatus.QUEUED.value, idempotency_key="k1")

    # QUEUED -> RESERVED
    CallStateMachine.transition(call, CallStatus.RESERVED)
    assert call.status == CallStatus.RESERVED.value

    # RESERVED -> INITIATED
    CallStateMachine.transition(call, CallStatus.INITIATED)
    assert call.status == CallStatus.INITIATED.value

    # INITIATED -> RINGING
    CallStateMachine.transition(call, CallStatus.RINGING)
    assert call.status == CallStatus.RINGING.value

    # RINGING -> ANSWERED
    CallStateMachine.transition(call, CallStatus.ANSWERED)
    assert call.status == CallStatus.ANSWERED.value

    # ANSWERED -> BRIDGING
    CallStateMachine.transition(call, CallStatus.BRIDGING)
    assert call.status == CallStatus.BRIDGING.value

    # BRIDGING -> CONNECTED
    CallStateMachine.transition(call, CallStatus.CONNECTED)
    assert call.status == CallStatus.CONNECTED.value

    # CONNECTED -> COMPLETED (terminal)
    CallStateMachine.transition(call, CallStatus.COMPLETED)
    assert call.status == CallStatus.COMPLETED.value


def test_call_answered_to_bridging_transition():
    # Test valid ANSWERED -> BRIDGING transition mechanics
    call = CallRecord(id=2, campaign_id=1, borrower_id=1, status=CallStatus.ANSWERED.value, idempotency_key="k2")
    res = CallStateMachine.process_event(call, CallStatus.BRIDGING)
    assert res.success is True
    assert res.applied is True
    assert call.status == CallStatus.BRIDGING.value


def test_call_zero_orphan_cancellation_from_answered_enters_cancel_requested():
    """
    CORRECTED TEST:
    An answered call CANNOT directly transition to terminal CANCELLED.
    It must first enter CANCEL_REQUESTED while carrier cancellation is dispatched.
    Only confirmed carrier termination permits CANCELLED.
    """
    call = CallRecord(id=3, campaign_id=1, borrower_id=1, status=CallStatus.ANSWERED.value, idempotency_key="k3")

    # Direct transition to CANCELLED from ANSWERED is illegal
    with pytest.raises(InvalidStateTransitionError):
        CallStateMachine.transition(call, CallStatus.CANCELLED)

    # 1. First enters CANCEL_REQUESTED
    res1 = CallStateMachine.process_event(
        call,
        CallStatus.CANCEL_REQUESTED,
        failure_reason="SAFETY_ABANDONED_AGENT_UNAVAILABLE_AT_BRIDGE"
    )
    assert res1.success is True
    assert res1.applied is True
    assert call.status == CallStatus.CANCEL_REQUESTED.value
    assert call.failure_reason == "SAFETY_ABANDONED_AGENT_UNAVAILABLE_AT_BRIDGE"

    # 2. Confirmed carrier termination allows transition to terminal CANCELLED
    res2 = CallStateMachine.process_event(call, CallStatus.CANCELLED)
    assert res2.success is True
    assert res2.applied is True
    assert call.status == CallStatus.CANCELLED.value


def test_call_failed_arriving_after_connected():
    """Network drop mid-call transitions from CONNECTED to FAILED."""
    call = CallRecord(id=4, campaign_id=1, borrower_id=1, status=CallStatus.CONNECTED.value, idempotency_key="k4")
    res = CallStateMachine.process_event(call, CallStatus.FAILED, failure_reason="NETWORK_AUDIO_DROP")
    assert res.success is True
    assert res.applied is True
    assert call.status == CallStatus.FAILED.value
    assert call.failure_reason == "NETWORK_AUDIO_DROP"


def test_cancellation_confirmation_after_reconciliation_transition():
    """
    If cancellation timed out into RECONCILIATION_REQUIRED, subsequent carrier
    confirmation webhook CANCELLED must cleanly transition the call to CANCELLED.
    """
    call = CallRecord(id=5, campaign_id=1, borrower_id=1, status=CallStatus.CANCEL_REQUESTED.value, idempotency_key="k5")

    # Timeout moves to RECONCILIATION_REQUIRED
    res1 = CallStateMachine.process_event(call, CallStatus.RECONCILIATION_REQUIRED)
    assert res1.applied is True
    assert call.status == CallStatus.RECONCILIATION_REQUIRED.value

    # Confirmed cancellation webhook arrives later
    res2 = CallStateMachine.process_event(call, CallStatus.CANCELLED)
    assert res2.success is True
    assert res2.applied is True
    assert call.status == CallStatus.CANCELLED.value


def test_late_answered_events_cannot_resurrect_confirmed_terminal_call():
    """A late ANSWERED event arriving after COMPLETED, FAILED, or CANCELLED must be dropped."""
    # Terminal COMPLETED
    call_completed = CallRecord(id=6, campaign_id=1, borrower_id=1, status=CallStatus.COMPLETED.value, idempotency_key="k6")
    res1 = CallStateMachine.process_event(call_completed, CallStatus.ANSWERED)
    assert res1.applied is False
    assert res1.is_terminal is True
    assert call_completed.status == CallStatus.COMPLETED.value

    # Terminal CANCELLED
    call_cancelled = CallRecord(id=7, campaign_id=1, borrower_id=1, status=CallStatus.CANCELLED.value, idempotency_key="k7")
    res2 = CallStateMachine.process_event(call_cancelled, CallStatus.ANSWERED)
    assert res2.applied is False
    assert res2.is_terminal is True
    assert call_cancelled.status == CallStatus.CANCELLED.value

    # Terminal FAILED
    call_failed = CallRecord(id=8, campaign_id=1, borrower_id=1, status=CallStatus.FAILED.value, idempotency_key="k8")
    res3 = CallStateMachine.process_event(call_failed, CallStatus.ANSWERED)
    assert res3.applied is False
    assert res3.is_terminal is True
    assert call_failed.status == CallStatus.FAILED.value


def test_duplicate_terminal_events_are_idempotent():
    """Receiving duplicate CANCELLED, COMPLETED, or FAILED events is idempotent."""
    call = CallRecord(id=9, campaign_id=1, borrower_id=1, status=CallStatus.CANCELLED.value, idempotency_key="k9")
    res = CallStateMachine.process_event(call, CallStatus.CANCELLED)
    assert res.applied is False
    assert res.is_duplicate is True
    assert res.is_terminal is True
    assert call.status == CallStatus.CANCELLED.value


def test_duplicate_answered_events():
    """Receiving duplicate ANSWERED events when ANSWERED, BRIDGING, or CONNECTED is idempotent."""
    call = CallRecord(id=10, campaign_id=1, borrower_id=1, status=CallStatus.ANSWERED.value, idempotency_key="k10")
    res1 = CallStateMachine.process_event(call, CallStatus.ANSWERED)
    assert res1.applied is False
    assert res1.is_duplicate is True

    call.status = CallStatus.BRIDGING.value
    res2 = CallStateMachine.process_event(call, CallStatus.ANSWERED)
    assert res2.applied is False
    assert res2.is_duplicate is True

    call.status = CallStatus.CONNECTED.value
    res3 = CallStateMachine.process_event(call, CallStatus.ANSWERED)
    assert res3.applied is False
    assert res3.is_duplicate is True


def test_ringing_arriving_after_answered():
    """180 Ringing arriving after 200 Answered is detected as an out-of-order event and dropped."""
    call = CallRecord(id=11, campaign_id=1, borrower_id=1, status=CallStatus.ANSWERED.value, idempotency_key="k11")

    with pytest.raises(OutOfOrderEventError):
        CallStateMachine.transition(call, CallStatus.RINGING)

    res = CallStateMachine.process_event(call, CallStatus.RINGING)
    assert res.applied is False
    assert res.is_out_of_order is True
    assert call.status == CallStatus.ANSWERED.value


def test_events_arriving_after_confirmed_terminal_states():
    """Any non-terminal event arriving after a call is confirmed terminal is discarded without mutating state."""
    call = CallRecord(id=12, campaign_id=1, borrower_id=1, status=CallStatus.COMPLETED.value, idempotency_key="k12")

    for status in [CallStatus.RINGING, CallStatus.BRIDGING, CallStatus.CONNECTED, CallStatus.CANCEL_REQUESTED]:
        res = CallStateMachine.process_event(call, status)
        assert res.applied is False
        assert res.is_terminal is True
        assert call.status == CallStatus.COMPLETED.value
