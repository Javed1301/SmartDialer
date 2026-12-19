"""Centralized environment-based configuration using pydantic-settings."""
from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEFAULT_SECRETS = {
    "dev-only-change-me-in-production-min-32-chars",
    "change-me-admin",
    "change-me-supervisor",
    "change-me-viewer",
    "secret-mock-a",
    "secret-mock-b",
}


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "SmartDialer"
    app_env: str = "development"  # development | staging | production
    debug: bool = True
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    log_format: str = "text"  # text | json

    # Persistence & Redis
    database_url: str = "sqlite+aiosqlite:///./smartdialer.db"
    redis_url: str = "redis://localhost:6379/0"
    rate_limit_enabled: bool = True
    rate_limit_dialer_per_minute: int = 60
    rate_limit_webhook_per_minute: int = 600

    # CORS (comma-separated list)
    cors_origins: str = (
        "http://localhost:3000,http://localhost:5173,"
        "http://127.0.0.1:8000,http://localhost:8000"
    )

    # Authentication & RBAC
    auth_enabled: bool = True
    jwt_secret: str = "dev-only-change-me-in-production-min-32-chars"
    jwt_expires_minutes: int = 480
    admin_username: str = "admin"
    admin_password: str = "change-me-admin"
    supervisor_username: str = "supervisor"
    supervisor_password: str = "change-me-supervisor"
    viewer_username: str = "viewer"
    viewer_password: str = "change-me-viewer"
    api_key_admin: str = ""

    # Telecom Provider Webhook Secrets
    webhook_secret_mock_a: str = "secret-mock-a"
    webhook_secret_mock_b: str = "secret-mock-b"

    # Worker Runtime
    run_workers_in_api: bool = False
    recovery_interval_seconds: float = 5.0
    outbox_poll_interval_seconds: float = 1.0
    outbox_batch_size: int = 20
    enable_campaign_scheduler: bool = False
    scheduler_interval_seconds: float = 5.0

    # Dialing Engine & Safety Thresholds
    default_heartbeat_timeout_seconds: int = 45
    default_stale_reservation_timeout_seconds: int = 30
    default_in_flight_timeout_seconds: int = 60
    default_cooldown_period_seconds: int = 300
    default_max_attempts_per_borrower: int = 3
    max_overdial_ratio: float = 3.0
    max_permitted_abandon_rate: float = 0.03
    provider_outage_error_rate_threshold: float = 0.25
    agent_drop_rate_emergency_threshold: float = 0.30

    # Future integrations (Days 3–5)
    ml_model_path: str = "models/answer_prob_v1.joblib"
    llm_provider: str = "deterministic"  # deterministic | gemini | openai | anthropic
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-sonnet-latest"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    slack_webhook_url: str = ""
    enable_agent_sweep: bool = False
    agent_sweep_interval_seconds: float = 60.0

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def cors_origin_list(self) -> List[str]:
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        if self.is_production:
            return [o for o in origins if o != "*"]
        return origins

    def validate_production_secrets(self) -> None:
        """Fail fast in production if insecure default secrets or wildcard CORS remain."""
        if not self.is_production:
            return

        violations: List[str] = []
        checks = {
            "JWT_SECRET": self.jwt_secret,
            "ADMIN_PASSWORD": self.admin_password,
            "SUPERVISOR_PASSWORD": self.supervisor_password,
            "VIEWER_PASSWORD": self.viewer_password,
            "WEBHOOK_SECRET_MOCK_A": self.webhook_secret_mock_a,
            "WEBHOOK_SECRET_MOCK_B": self.webhook_secret_mock_b,
        }
        for name, value in checks.items():
            if not value or value in _INSECURE_DEFAULT_SECRETS:
                violations.append(f"{name} uses an empty or default development value")

        if len(self.jwt_secret) < 32:
            violations.append("JWT_SECRET must be at least 32 characters in production")

        if "*" in [o.strip() for o in self.cors_origins.split(",")]:
            violations.append("CORS_ORIGINS cannot include '*' in production")

        if violations:
            raise ValueError(
                "Insecure production configuration: " + "; ".join(violations)
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (call cache_clear() in tests when changing env)."""
    return Settings()
