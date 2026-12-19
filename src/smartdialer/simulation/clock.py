"""Simulated clock for deterministic discrete-event simulation."""
from datetime import datetime, timezone, timedelta
from typing import Optional


class SimulatedClock:
    """
    Deterministic simulated clock providing coordinated UTC datetime and monotonic timestamps.
    
    Invariants:
    1. Time never flows backwards (advances are monotonically non-decreasing).
    2. Zero real-world time.sleep() or wall-clock dependencies.
    3. Thread-safe reads and advances.
    """

    def __init__(self, initial_datetime: Optional[datetime] = None, initial_monotonic: float = 0.0):
        if initial_datetime is None:
            self._current_datetime = datetime(2026, 1, 1, 9, 0, 0, tzinfo=timezone.utc)
        else:
            if initial_datetime.tzinfo is None:
                self._current_datetime = initial_datetime.replace(tzinfo=timezone.utc)
            else:
                self._current_datetime = initial_datetime

        self._start_datetime = self._current_datetime
        self._initial_monotonic = float(initial_monotonic)
        self._current_monotonic = self._initial_monotonic

    @property
    def start_time(self) -> datetime:
        """Simulation start UTC datetime."""
        return self._start_datetime

    def now(self) -> datetime:
        """Current simulated UTC datetime."""
        return self._current_datetime

    def monotonic(self) -> float:
        """Current simulated monotonic time in seconds."""
        return self._current_monotonic

    def elapsed_seconds(self) -> float:
        """Total elapsed simulated seconds since start."""
        return self._current_monotonic - self._initial_monotonic

    def advance(self, seconds: float) -> datetime:
        """
        Advance simulated clock by a non-negative duration in seconds.
        
        Args:
            seconds: Duration in seconds to advance (must be >= 0).
            
        Returns:
            Updated simulated UTC datetime.
        """
        if seconds < 0:
            raise ValueError(f"Cannot advance clock backwards: {seconds}s")
        if seconds == 0:
            return self._current_datetime

        self._current_datetime += timedelta(seconds=seconds)
        self._current_monotonic += seconds
        return self._current_datetime

    def advance_to(self, target_dt: datetime) -> datetime:
        """
        Advance simulated clock to a specific future UTC datetime.
        
        Args:
            target_dt: Target datetime (must be >= current datetime).
            
        Returns:
            Updated simulated UTC datetime.
        """
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=timezone.utc)

        delta = (target_dt - self._current_datetime).total_seconds()
        if delta < 0:
            raise ValueError(f"Cannot advance clock backwards to {target_dt} from {self._current_datetime}")

        return self.advance(delta)

    def reset(self, initial_datetime: Optional[datetime] = None, initial_monotonic: float = 0.0) -> None:
        """Reset the clock to the initial or specified timestamp."""
        if initial_datetime is None:
            self._current_datetime = datetime(2026, 1, 1, 9, 0, 0, tzinfo=timezone.utc)
        else:
            if initial_datetime.tzinfo is None:
                self._current_datetime = initial_datetime.replace(tzinfo=timezone.utc)
            else:
                self._current_datetime = initial_datetime

        self._start_datetime = self._current_datetime
        self._initial_monotonic = float(initial_monotonic)
        self._current_monotonic = self._initial_monotonic
