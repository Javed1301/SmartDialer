"""Unit tests for telecom provider abstraction, mock providers, and registry."""
import asyncio
import pytest

from smartdialer.infrastructure.providers.base import (
    ITelecomProvider,
    InitiateCallRequest,
    InitiateCallResponse,
    CancelCallRequest,
    CancelCallResponse,
    CallStatusRequest,
    CallStatusResponse,
    ProviderSubmissionOutcome,
    ProviderCancellationOutcome,
    ProviderCallStatus,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB
from smartdialer.infrastructure.providers.registry import (
    TelecomProviderRegistry,
    UnknownProviderError,
)


@pytest.mark.asyncio
async def test_mock_provider_a_satisfies_interface():
    """Verify MockProviderA adheres to ITelecomProvider and returns predictable responses."""
    provider = MockProviderA(name="test_a", latency_seconds=0.0)
    assert isinstance(provider, ITelecomProvider)
    assert provider.name == "test_a"

    req = InitiateCallRequest(
        call_id=1,
        campaign_id=10,
        borrower_id=100,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="key_12345",
    )
    res = await provider.initiate_call(req)
    assert res.is_accepted
    assert res.outcome == ProviderSubmissionOutcome.ACCEPTED
    assert res.provider_call_id is not None
    assert res.provider_call_id.startswith("mock_a_")

    # Status lookup
    status_res = await provider.get_call_status(res.provider_call_id)
    assert status_res.status == ProviderCallStatus.INITIATED

    # Cancellation
    cancel_res = await provider.cancel_call(res.provider_call_id)
    assert cancel_res.is_confirmed
    assert cancel_res.outcome == ProviderCancellationOutcome.CONFIRMED

    # Post-cancellation status
    post_status = await provider.get_call_status(res.provider_call_id)
    assert post_status.status == ProviderCallStatus.TERMINATED


@pytest.mark.asyncio
async def test_mock_provider_a_idempotency_preservation():
    """Verify MockProviderA returns the exact same provider_call_id for identical idempotency keys."""
    provider = MockProviderA(name="test_a_idem", latency_seconds=0.0)
    req = InitiateCallRequest(
        call_id=2,
        campaign_id=10,
        borrower_id=101,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="stable_key_999",
    )

    res1 = await provider.initiate_call(req)
    res2 = await provider.initiate_call(req)

    assert res1.provider_call_id == res2.provider_call_id
    assert res2.raw_payload.get("cached") is True
    metrics = provider.get_health_metrics()
    assert metrics["total_requests"] == 2
    assert metrics["active_cached_calls"] == 1


@pytest.mark.asyncio
async def test_mock_provider_a_explicit_rejection():
    """Verify MockProviderA correctly simulates definitive business rejections."""
    provider = MockProviderA(
        name="test_a_rej",
        latency_seconds=0.0,
        simulate_reject=True,
        rejection_code="INVALID_NUMBER",
        rejection_message="Destination phone number is unallocated",
    )
    req = InitiateCallRequest(
        call_id=3,
        campaign_id=10,
        borrower_id=102,
        phone_number="+15559999999",
        caller_id="+18005550199",
        idempotency_key="rej_key_001",
    )
    res = await provider.initiate_call(req)
    assert res.is_rejected
    assert res.outcome == ProviderSubmissionOutcome.REJECTED
    assert res.error_code == "INVALID_NUMBER"
    assert res.provider_call_id is None
    # Rejection should NOT be an infrastructure failure
    assert not res.is_infrastructure_failure


@pytest.mark.asyncio
async def test_mock_provider_b_satisfies_interface():
    """Verify MockProviderB adheres to ITelecomProvider and supports flakiness configuration."""
    provider = MockProviderB(name="test_b", latency_seconds=0.0)
    assert isinstance(provider, ITelecomProvider)
    assert provider.name == "test_b"

    req = InitiateCallRequest(
        call_id=4,
        campaign_id=10,
        borrower_id=103,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="b_key_100",
    )
    res = await provider.initiate_call(req)
    assert res.is_accepted
    assert res.outcome == ProviderSubmissionOutcome.ACCEPTED
    assert res.provider_call_id.startswith("mock_b_")

    # Idempotency
    res_idem = await provider.initiate_call(req)
    assert res_idem.provider_call_id == res.provider_call_id


@pytest.mark.asyncio
async def test_mock_provider_b_simulated_timeout():
    """Verify MockProviderB correctly simulates timeouts and distinguishes timeout outcome."""
    provider = MockProviderB(name="test_b_to", latency_seconds=0.0, timeout_rate=1.0)
    req = InitiateCallRequest(
        call_id=5,
        campaign_id=10,
        borrower_id=104,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="b_to_key_200",
    )
    res = await provider.initiate_call(req)
    assert res.is_timeout
    assert res.is_unknown
    assert res.outcome == ProviderSubmissionOutcome.TIMEOUT
    assert res.is_infrastructure_failure


@pytest.mark.asyncio
async def test_mock_provider_b_simulated_uncertainty():
    """Verify MockProviderB simulates uncertain submission outcomes (e.g. 500/502)."""
    provider = MockProviderB(name="test_b_unc", latency_seconds=0.0, uncertainty_rate=1.0)
    req = InitiateCallRequest(
        call_id=6,
        campaign_id=10,
        borrower_id=105,
        phone_number="+15551234567",
        caller_id="+18005550199",
        idempotency_key="b_unc_key_300",
    )
    res = await provider.initiate_call(req)
    assert res.is_unknown
    assert res.outcome == ProviderSubmissionOutcome.UNKNOWN
    assert res.is_infrastructure_failure


def test_telecom_provider_registry_resolution():
    """Verify TelecomProviderRegistry registers, resolves, and binds campaign providers."""
    registry = TelecomProviderRegistry()
    prov_a = MockProviderA(name="carrier_alpha", latency_seconds=0.0)
    prov_b = MockProviderB(name="carrier_beta", latency_seconds=0.0)

    registry.register(prov_a, set_as_default=True)
    registry.register(prov_b)

    assert registry.get() == prov_a
    assert registry.get("carrier_alpha") == prov_a
    assert registry.get("carrier_beta") == prov_b

    # Campaign binding
    registry.bind_campaign(campaign_id=42, provider_name="carrier_beta")
    assert registry.get_for_campaign(42) == prov_b
    assert registry.get_for_campaign(99) == prov_a  # Falls back to default


def test_telecom_provider_registry_unknown_name_rejection():
    """Verify TelecomProviderRegistry clearly rejects unknown provider names."""
    registry = TelecomProviderRegistry()
    prov_a = MockProviderA(name="carrier_one", latency_seconds=0.0)
    registry.register(prov_a)

    with pytest.raises(UnknownProviderError) as exc_info:
        registry.get("carrier_nonexistent")
    assert "Unknown telecom provider 'carrier_nonexistent'" in str(exc_info.value)
