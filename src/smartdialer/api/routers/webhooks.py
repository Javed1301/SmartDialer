"""Telecom provider webhook ingestion router."""
import json
import logging
from typing import Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError

from smartdialer.api.dependencies import get_provider_registry, get_event_processor, get_rate_limiter
from smartdialer.api.schemas.webhook import WebhookEventPayload, WebhookIngestResponse
from smartdialer.core.config import Settings, get_settings
from smartdialer.metrics.registry import WEBHOOK_EVENTS_TOTAL
from smartdialer.infrastructure.providers.registry import TelecomProviderRegistry, UnknownProviderError
from smartdialer.infrastructure.redis import RedisRateLimiter
from smartdialer.application.events.provider_event_processor import ProviderEventProcessor

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/providers", tags=["Webhooks"])


@router.post(
    "/{name}/events",
    response_model=WebhookIngestResponse,
    status_code=status.HTTP_200_OK,
    summary="Ingest inbound telecom carrier webhook event",
)
async def ingest_provider_event(
    name: str,
    request: Request,
    registry: TelecomProviderRegistry = Depends(get_provider_registry),
    processor: ProviderEventProcessor = Depends(get_event_processor),
    rate_limiter: RedisRateLimiter = Depends(get_rate_limiter),
    settings: Settings = Depends(get_settings),
) -> WebhookIngestResponse:
    """
    Ingest, authenticate, persist, and monotonically apply inbound carrier webhook events.

    Invariants:
    1. Provider name is validated against TelecomProviderRegistry.
    2. Webhook signature/authentication is verified before accepting payload.
    3. Malformed payloads are rejected with HTTP 400.
    4. Database unique constraint ensures idempotency. Duplicate deliveries are harmless.
    5. No slow provider calls are made inside the request handler.
    """
    # 0. Rate limit per provider
    if settings.rate_limit_enabled:
        rl = await rate_limiter.check(
            route="webhook_ingest",
            client_key=name,
            limit=settings.rate_limit_webhook_per_minute,
            window_seconds=60,
        )
        if not rl.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Webhook ingestion rate limit exceeded.",
                headers={"Retry-After": str(rl.retry_after_seconds)},
            )

    # 1. Resolve Provider
    try:
        provider = registry.get(name)
    except (UnknownProviderError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown telecom provider '{name}'.",
        )

    # 2. Read raw request payload and headers for signature verification
    try:
        raw_body: bytes = await request.body()
    except Exception as exc:
        logger.warning("Failed to read raw webhook request body: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unable to read request payload.",
        )

    # 3. Authenticate / Verify Signature
    headers_dict = dict(request.headers)
    is_valid = provider.verify_webhook_signature(raw_payload=raw_body, headers=headers_dict)
    if not is_valid:
        logger.warning("Rejected unauthenticated webhook for provider '%s'", name)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing provider authentication signature.",
        )

    # 4. Parse JSON
    try:
        raw_body_str = raw_body.decode("utf-8")
        payload_data = json.loads(raw_body_str)
        if not isinstance(payload_data, dict):
            raise ValueError("Payload must be a JSON object")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Malformed JSON payload: {exc}",
        )

    # 5. Validate schema
    try:
        validated_payload = WebhookEventPayload(**payload_data)
    except ValidationError as err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Payload schema validation failed: {err}",
        )

    # 6. Ingest, persist, deduplicate, and process
    try:
        result = await processor.ingest_and_process(
            provider_name=name,
            payload=payload_data,
            raw_payload_str=raw_body_str,
        )
    except Exception as exc:
        logger.error("Internal error processing event for '%s': %s", name, exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal error processing provider event.",
        )

    WEBHOOK_EVENTS_TOTAL.labels(provider=name, outcome=result.outcome).inc()

    return WebhookIngestResponse(
        status=result.status.value,
        outcome=result.outcome,
        applied=result.applied,
        event_id=result.event_id,
        call_id=result.call_id,
        previous_status=result.previous_call_status,
        new_status=result.new_call_status,
        message=result.message,
    )
