"""Unit tests for Agent Finite State Machine (AgentStateMachine)."""
from datetime import datetime, timedelta, timezone

import pytest

from smartdialer.domain.enums import AgentStatus
from smartdialer.domain.exceptions import InvalidStateTransitionError
from smartdialer.domain.models.agent import Agent
from smartdialer.domain.state_machines.agent_fsm import AgentStateMachine


def test_agent_valid_lifecycle_transitions():
    agent = Agent(name="Bob", status=AgentStatus.OFFLINE.value)

    # OFFLINE -> AVAILABLE
    AgentStateMachine.transition(agent, AgentStatus.AVAILABLE)
    assert agent.status == AgentStatus.AVAILABLE.value

    # AVAILABLE -> RESERVED
    now = datetime.now(timezone.utc)
    agent.last_heartbeat_at = now
    AgentStateMachine.transition(agent, AgentStatus.RESERVED, now=now, validate_heartbeat=True, call_id=42)
    assert agent.status == AgentStatus.RESERVED.value
    assert agent.current_call_id == 42

    # RESERVED -> DIALING
    AgentStateMachine.transition(agent, AgentStatus.DIALING)
    assert agent.status == AgentStatus.DIALING.value

    # DIALING -> BRIDGING
    AgentStateMachine.transition(agent, AgentStatus.BRIDGING, now=now, validate_heartbeat=True)
    assert agent.status == AgentStatus.BRIDGING.value

    # BRIDGING -> CONNECTED
    AgentStateMachine.transition(agent, AgentStatus.CONNECTED)
    assert agent.status == AgentStatus.CONNECTED.value

    # CONNECTED -> WRAP_UP
    AgentStateMachine.transition(agent, AgentStatus.WRAP_UP)
    assert agent.status == AgentStatus.WRAP_UP.value

    # WRAP_UP -> AVAILABLE (clears call assignment)
    AgentStateMachine.transition(agent, AgentStatus.AVAILABLE)
    assert agent.status == AgentStatus.AVAILABLE.value
    assert agent.current_call_id is None


def test_agent_breaks_and_resumes():
    agent = Agent(name="Alice", status=AgentStatus.AVAILABLE.value)

    # AVAILABLE -> PAUSED
    AgentStateMachine.transition(agent, AgentStatus.PAUSED)
    assert agent.status == AgentStatus.PAUSED.value

    # PAUSED -> AVAILABLE
    AgentStateMachine.transition(agent, AgentStatus.AVAILABLE)
    assert agent.status == AgentStatus.AVAILABLE.value


def test_agent_quarantine_transitions():
    # RESERVED -> AGENT_OCCUPANCY_UNKNOWN (submission timeout)
    agent = Agent(name="Charlie", status=AgentStatus.RESERVED.value, current_call_id=10)
    AgentStateMachine.transition(agent, AgentStatus.AGENT_OCCUPANCY_UNKNOWN)
    assert agent.status == AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value

    # AGENT_OCCUPANCY_UNKNOWN -> BRIDGING (late answer match)
    AgentStateMachine.transition(agent, AgentStatus.BRIDGING)
    assert agent.status == AgentStatus.BRIDGING.value

    # Reset to AGENT_OCCUPANCY_UNKNOWN -> AVAILABLE (authoritative absence confirmed)
    agent.status = AgentStatus.AGENT_OCCUPANCY_UNKNOWN.value
    AgentStateMachine.transition(agent, AgentStatus.AVAILABLE)
    assert agent.status == AgentStatus.AVAILABLE.value
    assert agent.current_call_id is None


def test_agent_prohibited_transitions():
    agent = Agent(name="Dave", status=AgentStatus.OFFLINE.value)

    # OFFLINE -> RESERVED is strictly disallowed
    with pytest.raises(InvalidStateTransitionError):
        AgentStateMachine.transition(agent, AgentStatus.RESERVED)

    # OFFLINE -> CONNECTED is disallowed
    with pytest.raises(InvalidStateTransitionError):
        AgentStateMachine.transition(agent, AgentStatus.CONNECTED)

    # PAUSED -> CONNECTED is disallowed
    agent.status = AgentStatus.PAUSED.value
    with pytest.raises(InvalidStateTransitionError):
        AgentStateMachine.transition(agent, AgentStatus.CONNECTED)

    # DIALING -> WRAP_UP without bridge or connect is disallowed
    agent.status = AgentStatus.DIALING.value
    with pytest.raises(InvalidStateTransitionError):
        AgentStateMachine.transition(agent, AgentStatus.WRAP_UP)


def test_agent_stale_heartbeat_rejects_reservation():
    now = datetime.now(timezone.utc)
    stale_heartbeat = now - timedelta(seconds=60)  # > 45s threshold
    agent = Agent(
        name="Eve",
        status=AgentStatus.AVAILABLE.value,
        last_heartbeat_at=stale_heartbeat,
    )

    # Attempting to reserve agent with stale heartbeat raises InvalidStateTransitionError
    with pytest.raises(InvalidStateTransitionError) as exc_info:
        AgentStateMachine.transition(
            agent,
            AgentStatus.RESERVED,
            now=now,
            validate_heartbeat=True,
            call_id=99,
        )
    assert "Heartbeat is stale" in str(exc_info.value)
    # Agent remains in AVAILABLE
    assert agent.status == AgentStatus.AVAILABLE.value
