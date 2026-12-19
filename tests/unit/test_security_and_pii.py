"""Unit tests for JWT auth, RBAC, PII masking, log scrubbing, and production secret guards."""
import time

import pytest

from smartdialer.core.config import Settings
from smartdialer.core.logging import scrub_pii
from smartdialer.core.security import (
    UserRole,
    authenticate_credentials,
    create_access_token,
    decode_access_token,
    mask_name,
    mask_phone_number,
)
from smartdialer.infrastructure.providers.mock_provider_a import MockProviderA
from smartdialer.infrastructure.providers.mock_provider_b import MockProviderB


def test_jwt_roundtrip_and_tamper_rejection():
    secret = "unit-test-secret-with-plenty-of-length-1234"
    token = create_access_token("alice", UserRole.SUPERVISOR, secret=secret, expires_minutes=10)
    payload = decode_access_token(token, secret=secret)
    assert payload["sub"] == "alice"
    assert payload["role"] == "supervisor"

    # Wrong secret must fail
    with pytest.raises(ValueError, match="signature"):
        decode_access_token(token, secret="wrong-secret-value")

    # Tampered payload must fail
    header, body, sig = token.split(".")
    tampered = f"{header}.{body[:-1]}A.{sig}"
    with pytest.raises(ValueError):
        decode_access_token(tampered, secret=secret)


def test_jwt_expiration_rejected(monkeypatch):
    secret = "unit-test-secret-with-plenty-of-length-1234"
    token = create_access_token("alice", UserRole.VIEWER, secret=secret, expires_minutes=1)
    future = int(time.time()) + 120
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(ValueError, match="expired"):
        decode_access_token(token, secret=secret)


def test_authenticate_credentials():
    settings = Settings()
    admin = authenticate_credentials(settings.admin_username, settings.admin_password, settings)
    assert admin is not None and admin.role == UserRole.ADMIN
    viewer = authenticate_credentials(settings.viewer_username, settings.viewer_password, settings)
    assert viewer is not None and viewer.role == UserRole.VIEWER
    assert authenticate_credentials("admin", "wrong-pass", settings) is None


def test_pii_masking_and_log_scrubbing():
    assert mask_phone_number("+18005550188") == "***-***-0188"
    assert mask_phone_number("1234") == "****"
    assert mask_phone_number("") == "***"
    assert mask_name("Jane Debtor") == "J*** D***"
    assert mask_name("A") == "*"
    assert "[REDACTED_PHONE]" in scrub_pii("Calling borrower at +1-555-867-5309 now")
    assert "867-5309" not in scrub_pii("Calling borrower at +1-555-867-5309 now")


def test_production_secret_validation_fails_fast():
    prod_insecure = Settings(app_env="production")
    with pytest.raises(ValueError, match="Insecure production configuration"):
        prod_insecure.validate_production_secrets()

    prod_secure = Settings(
        app_env="production",
        jwt_secret="x" * 40,
        admin_password="strong-admin-password-1",
        supervisor_password="strong-supervisor-password-1",
        viewer_password="strong-viewer-password-1",
        webhook_secret_mock_a="strong-webhook-a",
        webhook_secret_mock_b="strong-webhook-b",
        cors_origins="https://smartdialer.example.com",
    )
    prod_secure.validate_production_secrets()


def test_production_disables_webhook_token_shortcuts(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    raw = b'{"event_type":"RINGING"}'

    for provider in (
        MockProviderA(name="mock_a", webhook_secret="strong-secret-a"),
        MockProviderB(name="mock_b", webhook_secret="strong-secret-b"),
    ):
        assert provider.verify_webhook_signature(raw, {"x-provider-signature": f"test-sig-{provider.name}"}) is False
        assert provider.verify_webhook_signature(raw, {"x-provider-signature": f"Bearer {provider.webhook_secret}"}) is False
        assert provider.verify_webhook_signature(raw, {"x-provider-signature": provider.webhook_secret}) is False
