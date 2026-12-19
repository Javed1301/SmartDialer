"""Telecom provider abstractions and implementations."""
from smartdialer.infrastructure.providers.base import (
    CallStatusRequest,
    CallStatusResponse,
    CancelCallRequest,
    CancelCallResponse,
    InitiateCallRequest,
    InitiateCallResponse,
    ITelecomProvider,
    ProviderCallStatus,
    ProviderCancellationOutcome,
    ProviderSubmissionOutcome,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import (
    TelecomProviderRegistry,
    UnknownProviderError,
)

__all__ = [
    "ITelecomProvider",
    "InitiateCallRequest",
    "InitiateCallResponse",
    "CancelCallRequest",
    "CancelCallResponse",
    "CallStatusRequest",
    "CallStatusResponse",
    "ProviderSubmissionOutcome",
    "ProviderCancellationOutcome",
    "ProviderCallStatus",
    "MockProviderA",
    "MockProviderB",
    "TelecomProviderRegistry",
    "UnknownProviderError",
]
