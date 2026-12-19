"""Data models for discrete-event simulation."""
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, IntEnum
from typing import Dict, Any, Optional


class EventPriority(IntEnum):
    """
    Priority ordering for events scheduled at the exact same timestamp.
    Lower numerical value indicates higher priority (processed first).
    """
    CRITICAL = 0       # Circuit trips, immediate emergency halts
    HIGH = 1           # Inbound carrier webhooks (ringing, answer, hangup)
    NORMAL = 2         # Outbox dispatches, call allocations
    LOW = 3            # Pacing cycle evaluations
    BACKGROUND = 4     # Heartbeats, recovery sweeps, invariant audits


class EventType(str, Enum):
    """Types of discrete events processed by the simulation engine."""
    # Dialer & Pacing Engine
    PACING_EVALUATION = "PACING_EVALUATION"
    DISPATCH_APPROVED_CALLS = "DISPATCH_APPROVED_CALLS"

    # Outbox & Dispatcher
    OUTBOX_DISPATCH = "OUTBOX_DISPATCH"

    # Carrier / Telephony Lifecycle
    CALL_INITIATED = "CALL_INITIATED"
    CALL_RINGING = "CALL_RINGING"
    CALL_ANSWERED = "CALL_ANSWERED"
    CALL_BRIDGING = "CALL_BRIDGING"
    CALL_CONNECTED = "CALL_CONNECTED"
    CALL_COMPLETED = "CALL_COMPLETED"
    CALL_FAILED = "CALL_FAILED"
    CALL_TIMEOUT = "CALL_TIMEOUT"

    # Inbound Webhooks
    WEBHOOK_DELIVERY = "WEBHOOK_DELIVERY"

    # Agent Lifecycle
    AGENT_HEARTBEAT = "AGENT_HEARTBEAT"
    AGENT_AVAILABILITY_CHANGE = "AGENT_AVAILABILITY_CHANGE"
    AGENT_WRAPUP_COMPLETE = "AGENT_WRAPUP_COMPLETE"

    # Recovery & Supervision
    RECOVERY_SWEEP = "RECOVERY_SWEEP"
    SAFETY_INVARIANT_AUDIT = "SAFETY_INVARIANT_AUDIT"

    # Carrier Environment Mutations (Scenario D)
    PROVIDER_OUTAGE_START = "PROVIDER_OUTAGE_START"
    PROVIDER_OUTAGE_END = "PROVIDER_OUTAGE_END"
    PROVIDER_LATENCY_SPIKE_START = "PROVIDER_LATENCY_SPIKE_START"
    PROVIDER_LATENCY_SPIKE_END = "PROVIDER_LATENCY_SPIKE_END"
    WORKLOAD_PROFILE_SHIFT = "WORKLOAD_PROFILE_SHIFT"


@dataclass(order=True)
class SimulationEvent:
    """
    Deterministic simulation event stored in priority queue.
    
    Sorting key is: (timestamp, priority, sequence_id)
    """
    timestamp: datetime
    priority: EventPriority = field(default=EventPriority.NORMAL)
    sequence_id: int = field(default=0)
    
    # Non-compared fields
    event_type: EventType = field(compare=False, default=EventType.PACING_EVALUATION)
    payload: Dict[str, Any] = field(compare=False, default_factory=dict)
    description: str = field(compare=False, default="")

    def __post_init__(self):
        if isinstance(self.priority, int) and not isinstance(self.priority, EventPriority):
            self.priority = EventPriority(self.priority)
        if isinstance(self.event_type, str) and not isinstance(self.event_type, EventType):
            self.event_type = EventType(self.event_type)
