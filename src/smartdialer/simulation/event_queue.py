"""Deterministic priority queue for simulation discrete events."""
import heapq
from datetime import datetime
from typing import Any, Dict, List, Optional

from smartdialer.simulation.models import EventPriority, EventType, SimulationEvent


class SimulationEventQueue:
    """
    Deterministic Priority Queue ordered by:
    1. Event timestamp (earliest first).
    2. Event priority (EventPriority enum; lower value = higher priority).
    3. Monotonic sequence ID (FIFO tie-breaker).
    
    Guarantees 100% reproducible execution ordering across identical random seeds.
    """

    def __init__(self):
        self._heap: List[SimulationEvent] = []
        self._sequence_counter: int = 0
        self._total_pushed: int = 0
        self._total_popped: int = 0

    @property
    def total_pushed(self) -> int:
        return self._total_pushed

    @property
    def total_popped(self) -> int:
        return self._total_popped

    def is_empty(self) -> bool:
        return len(self._heap) == 0

    def __len__(self) -> int:
        return len(self._heap)

    def schedule(
        self,
        event_type: EventType,
        timestamp: datetime,
        payload: Optional[Dict[str, Any]] = None,
        priority: EventPriority = EventPriority.NORMAL,
        description: str = "",
    ) -> SimulationEvent:
        """
        Schedule a new simulation event into the priority queue.
        
        Args:
            event_type: Type of event to trigger.
            timestamp: Scheduled execution timestamp.
            payload: Arbitrary event payload dictionary.
            priority: Event priority for tie-breaking.
            description: Human-readable description.
            
        Returns:
            Created SimulationEvent.
        """
        self._sequence_counter += 1
        event = SimulationEvent(
            timestamp=timestamp,
            priority=priority,
            sequence_id=self._sequence_counter,
            event_type=event_type,
            payload=payload or {},
            description=description,
        )
        heapq.heappush(self._heap, event)
        self._total_pushed += 1
        return event

    def push(self, event: SimulationEvent) -> None:
        """Push an existing SimulationEvent into the queue."""
        if event.sequence_id == 0:
            self._sequence_counter += 1
            event.sequence_id = self._sequence_counter
        heapq.heappush(self._heap, event)
        self._total_pushed += 1

    def pop(self) -> SimulationEvent:
        """Pop the earliest next event from the queue."""
        if not self._heap:
            raise IndexError("Cannot pop from an empty SimulationEventQueue")
        event = heapq.heappop(self._heap)
        self._total_popped += 1
        return event

    def peek(self) -> Optional[SimulationEvent]:
        """Inspect the earliest next event without removing it."""
        return self._heap[0] if self._heap else None

    def clear(self) -> None:
        """Empty the queue and reset sequence counter."""
        self._heap.clear()
        self._sequence_counter = 0
        self._total_pushed = 0
        self._total_popped = 0
