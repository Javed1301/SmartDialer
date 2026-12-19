"""Domain exceptions for SmartDialer."""


class SmartDialerDomainError(Exception):
    """Base domain error for SmartDialer."""
    pass


SmartDialerError = SmartDialerDomainError


class InvalidStateTransitionError(SmartDialerDomainError):
    """Raised when an invalid state transition is attempted."""
    def __init__(self, entity: str, current_state: str, attempted_state: str, reason: str = ""):
        self.entity = entity
        self.current_state = current_state
        self.attempted_state = attempted_state
        self.reason = reason
        msg = f"Invalid transition for {entity}: {current_state} -> {attempted_state}."
        if reason:
            msg += f" Reason: {reason}"
        super().__init__(msg)


class TerminalStateError(InvalidStateTransitionError):
    """Raised when attempting to transition out of an absorbing terminal state."""
    def __init__(self, entity: str, terminal_state: str, attempted_state: str):
        super().__init__(
            entity=entity,
            current_state=terminal_state,
            attempted_state=attempted_state,
            reason="Cannot transition out of absorbing terminal state."
        )


class OutOfOrderEventError(SmartDialerDomainError):
    """Raised or noted when an event arrives with an earlier state rank than current state."""
    def __init__(self, call_id: int, current_status: str, event_status: str, current_rank: int, event_rank: int):
        self.call_id = call_id
        self.current_status = current_status
        self.event_status = event_status
        self.current_rank = current_rank
        self.event_rank = event_rank
        super().__init__(
            f"Call {call_id}: Out-of-order event {event_status} (rank {event_rank}) "
            f"arrived for call in {current_status} (rank {current_rank}). Event discarded."
        )


class ZeroOrphanSafetyViolation(SmartDialerDomainError):
    """Raised when a call answered without an eligible agent or heartbeat fails."""
    def __init__(self, call_id: int, reason: str):
        self.call_id = call_id
        self.reason = reason
        super().__init__(f"Zero-Orphan violation on Call {call_id}: {reason}")


class ConcurrencyConflictError(SmartDialerDomainError):
    """Raised when atomic CAS or conditional reservation fails due to concurrent modification."""
    pass
