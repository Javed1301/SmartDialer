"""Allocation and lease management result types."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class AllocationResult:
    """Structured result returned by CallAllocator."""
    success: bool
    call_id: Optional[int] = None
    agent_id: Optional[int] = None
    borrower_id: Optional[int] = None
    campaign_id: Optional[int] = None
    idempotency_key: Optional[str] = None
    outbox_event_id: Optional[int] = None
    reserved_until: Optional[datetime] = None
    failure_reason: Optional[str] = None
    error_message: Optional[str] = None
    retry_count: int = 0


@dataclass(frozen=True)
class LeaseReclamationResult:
    """Structured result returned by lease reclamation sweep."""
    reclaimed_calls_count: int = 0
    reclaimed_agents_count: int = 0
    reclaimed_borrowers_count: int = 0
    quarantined_agents_count: int = 0
    details: List[Dict[str, Any]] = field(default_factory=list)
