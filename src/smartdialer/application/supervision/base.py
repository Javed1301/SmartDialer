"""Base supervisory agent abstraction and invariant boundaries."""
import logging
from abc import ABC, abstractmethod

from smartdialer.application.supervision.models import SupervisoryResult
from smartdialer.application.supervision.telemetry import TelemetrySnapshot

logger = logging.getLogger(__name__)


class ISupervisoryAgent(ABC):
    """
    Abstract Base Class for all Bounded Supervisory Agents.
    
    CRITICAL ARCHITECTURAL INVARIANTS:
    1. Purely Advisory & Observational: Has zero operational authority.
    2. Cannot allocate agents, reserve borrowers, create calls, or dispatch telecom requests.
    3. Cannot mutate state machines, clear quarantines, or modify circuit breakers.
    4. Receives only an immutable TelemetrySnapshot; never receives writable DB sessions or clients.
    5. Returns a structured, immutable SupervisoryResult.
    """

    @property
    @abstractmethod
    def agent_name(self) -> str:
        """Unique identifying name of the supervisory agent."""
        pass

    @abstractmethod
    async def evaluate(
        self,
        telemetry: TelemetrySnapshot,
        correlation_id: str,
    ) -> SupervisoryResult:
        """
        Evaluate the provided telemetry snapshot and return structured advisory findings.
        
        Args:
            telemetry: Immutable, validated snapshot of operational state.
            correlation_id: Distributed correlation token for end-to-end tracing.
            
        Returns:
            SupervisoryResult containing findings, evidence, confidence, and advisory recommendations.
        """
        pass
