from enum import Enum


class AgentStatus(str, Enum):
    OFFLINE = "OFFLINE"
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    DIALING = "DIALING"
    BRIDGING = "BRIDGING"                               # Atomic claim in-progress; bridge authorized
    CONNECTED = "CONNECTED"
    WRAP_UP = "WRAP_UP"
    PAUSED = "PAUSED"
    AGENT_OCCUPANCY_UNKNOWN = "AGENT_OCCUPANCY_UNKNOWN" # Quarantined: bound call outcome unresolved


class CallStatus(str, Enum):
    QUEUED = "QUEUED"
    RESERVED = "RESERVED"
    INITIATED = "INITIATED"
    SUBMISSION_UNKNOWN = "SUBMISSION_UNKNOWN"             # Timeout during provider submission
    CANCEL_REQUESTED = "CANCEL_REQUESTED"                 # Carrier cancel requested; awaiting confirmed termination
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"   # Background reconciliation in progress
    RECONCILIATION_ESCALATED = "RECONCILIATION_ESCALATED" # Operational quarantine: provider outcome unresolved
    RINGING = "RINGING"
    ANSWERED = "ANSWERED"                                 # Borrower handset picked up; pre-bridge validated
    BRIDGING = "BRIDGING"                                 # Bridge authorized & claimed in DB; provider bridge executing
    CONNECTED = "CONNECTED"                               # Provider confirmed audio bridge complete
    COMPLETED = "COMPLETED"                               # Terminal (Normal Hangup)
    FAILED = "FAILED"                                     # Terminal (Confirmed Failure/Absence)
    CANCELLED = "CANCELLED"                               # Terminal (Authoritatively Confirmed Cancellation)


class DialingMode(str, Enum):
    PROGRESSIVE = "PROGRESSIVE"
    PREDICTIVE = "PREDICTIVE"


class SafetyDecisionType(str, Enum):
    APPROVE = "APPROVE"
    REDUCE = "REDUCE"
    REJECT = "REJECT"
    PROGRESSIVE_FALLBACK = "PROGRESSIVE_FALLBACK"


class CampaignStatus(str, Enum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    ARCHIVED = "ARCHIVED"


class BorrowerStatus(str, Enum):
    PENDING = "PENDING"
    RESERVED = "RESERVED"
    DIALING = "DIALING"
    CONNECTED = "CONNECTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    UNDER_RECONCILIATION = "UNDER_RECONCILIATION"


class OutboxStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"


class ProviderEventStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSED = "PROCESSED"
    DUPLICATE = "DUPLICATE"
    IGNORED = "IGNORED"
    FAILED = "FAILED"


class CancellationOutcome(str, Enum):
    """Outcome of attempting carrier cancellation."""
    CONFIRMED_TERMINATED = "CONFIRMED_TERMINATED"                     # Carrier confirms call has definitively terminated
    ACCEPTED_PENDING_CONFIRMATION = "ACCEPTED_PENDING_CONFIRMATION"   # HTTP 200/202 cancel request accepted, not terminated
    TIMEOUT = "TIMEOUT"                                               # Cancel request or lookup timed out
    UNKNOWN_ERROR = "UNKNOWN_ERROR"                                   # Carrier error or unknown outcome


# Invariant: Active/pending/quarantine call statuses where an assigned agent CANNOT take another call.
# Must include CANCEL_REQUESTED and RECONCILIATION_* so uniqueness protection is never prematurely released.
ACTIVE_CALL_STATUSES = (
    CallStatus.RESERVED.value,
    CallStatus.INITIATED.value,
    CallStatus.SUBMISSION_UNKNOWN.value,
    CallStatus.CANCEL_REQUESTED.value,
    CallStatus.RECONCILIATION_REQUIRED.value,
    CallStatus.RECONCILIATION_ESCALATED.value,
    CallStatus.RINGING.value,
    CallStatus.ANSWERED.value,
    CallStatus.BRIDGING.value,
    CallStatus.CONNECTED.value,
)

# Invariant: Absorbing terminal statuses representing confirmed provider termination that release the agent uniqueness constraint.
TERMINAL_CALL_STATUSES = (
    CallStatus.COMPLETED.value,
    CallStatus.FAILED.value,
    CallStatus.CANCELLED.value,
)
