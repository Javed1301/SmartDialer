"""Agent Finite State Machine enforcing strict occupancy and lifecycle transitions."""
from datetime import datetime, timezone
from typing import Dict, Set, Optional

from smartdialer.domain.enums import AgentStatus
from smartdialer.domain.exceptions import InvalidStateTransitionError
from smartdialer.domain.models.agent import Agent


class AgentStateMachine:
    """Finite State Machine governing Agent lifecycle and occupancy guarantees."""

    # Explicit transition matrix mapping current_state -> set of valid target states
    VALID_TRANSITIONS: Dict[AgentStatus, Set[AgentStatus]] = {
        AgentStatus.OFFLINE: {
            AgentStatus.AVAILABLE,
        },
        AgentStatus.AVAILABLE: {
            AgentStatus.RESERVED,
            AgentStatus.PAUSED,
            AgentStatus.OFFLINE,
        },
        AgentStatus.RESERVED: {
            AgentStatus.DIALING,
            AgentStatus.AVAILABLE,  # Dispatch cancelled pre-dispatch / recovery sweep
            AgentStatus.AGENT_OCCUPANCY_UNKNOWN,  # Carrier submission timed out
            AgentStatus.OFFLINE,  # Disconnect / heartbeat timeout
        },
        AgentStatus.DIALING: {
            AgentStatus.BRIDGING,  # Borrower picked up & bridge authorized
            AgentStatus.AVAILABLE,  # Call failed / unanswered / busy
            AgentStatus.AGENT_OCCUPANCY_UNKNOWN,  # Carrier connection dropped mid-ring
            AgentStatus.OFFLINE,  # Disconnect / heartbeat timeout
        },
        AgentStatus.BRIDGING: {
            AgentStatus.CONNECTED,  # Provider confirmed bridge audio established
            AgentStatus.AVAILABLE,  # Bridge failure clean release
            AgentStatus.DIALING,  # Bridge rollback / retry
            AgentStatus.AGENT_OCCUPANCY_UNKNOWN,  # Provider bridge outcome unknown
            AgentStatus.OFFLINE,  # Bridge failed and agent disconnected
        },
        AgentStatus.AGENT_OCCUPANCY_UNKNOWN: {
            AgentStatus.BRIDGING,  # Late answer authoritative match
            AgentStatus.AVAILABLE,  # Authoritative provider absence / termination confirmed
            AgentStatus.OFFLINE,  # Operator manual release
        },
        AgentStatus.CONNECTED: {
            AgentStatus.WRAP_UP,  # Normal call hangup
            AgentStatus.OFFLINE,  # Sudden network drop / emergency disconnect
        },
        AgentStatus.WRAP_UP: {
            AgentStatus.AVAILABLE,  # Wrap-up completed
            AgentStatus.PAUSED,  # Break after wrap-up
            AgentStatus.OFFLINE,  # Logout
        },
        AgentStatus.PAUSED: {
            AgentStatus.AVAILABLE,  # Resume work
            AgentStatus.OFFLINE,  # Logout
        },
    }

    @classmethod
    def can_transition(cls, from_state: AgentStatus, to_state: AgentStatus) -> bool:
        """Check if transition between two states is permitted."""
        valid_targets = cls.VALID_TRANSITIONS.get(from_state, set())
        return to_state in valid_targets

    @classmethod
    def validate_transition(
        cls,
        agent: Agent,
        target_status: AgentStatus,
        now: Optional[datetime] = None,
        validate_heartbeat: bool = False,
    ) -> None:
        """Validate whether the agent can transition to target_status."""
        current_status = AgentStatus(agent.status)

        if not cls.can_transition(current_status, target_status):
            raise InvalidStateTransitionError(
                entity=f"Agent(id={agent.id})",
                current_state=current_status.value,
                attempted_state=target_status.value,
                reason=f"Transition {current_status.value} -> {target_status.value} is not permitted by transition graph.",
            )

        # Invariant: Taking a call reservation requires an active, fresh heartbeat (< 45s)
        if validate_heartbeat and target_status in {AgentStatus.RESERVED, AgentStatus.BRIDGING}:
            if agent.is_heartbeat_stale(threshold_seconds=45.0, now=now):
                raise InvalidStateTransitionError(
                    entity=f"Agent(id={agent.id})",
                    current_state=current_status.value,
                    attempted_state=target_status.value,
                    reason="Heartbeat is stale (> 45s) or missing; reservation rejected.",
                )

    @classmethod
    def transition(
        cls,
        agent: Agent,
        target_status: AgentStatus,
        now: Optional[datetime] = None,
        validate_heartbeat: bool = False,
        call_id: Optional[int] = None,
    ) -> AgentStatus:
        """Execute validated state transition on an Agent entity in-memory."""
        cls.validate_transition(
            agent=agent,
            target_status=target_status,
            now=now,
            validate_heartbeat=validate_heartbeat,
        )

        previous_status = AgentStatus(agent.status)
        agent.status = target_status.value

        # Manage agent occupancy fields
        if target_status == AgentStatus.AVAILABLE:
            agent.current_call_id = None
            agent.reserved_until = None
            agent.bridge_lease_expires_at = None
        elif target_status in {AgentStatus.RESERVED, AgentStatus.DIALING, AgentStatus.BRIDGING, AgentStatus.CONNECTED}:
            if call_id is not None:
                agent.current_call_id = call_id
        elif target_status in {AgentStatus.OFFLINE, AgentStatus.PAUSED}:
            if previous_status in {AgentStatus.WRAP_UP, AgentStatus.AVAILABLE}:
                agent.current_call_id = None

        return target_status
