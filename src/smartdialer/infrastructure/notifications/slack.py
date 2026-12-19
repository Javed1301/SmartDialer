"""Optional Slack Incoming Webhook notifier for high-risk HITL escalations."""
import logging
from typing import Optional

import httpx

from smartdialer.core.config import Settings, get_settings
from smartdialer.core.logging import scrub_pii

logger = logging.getLogger(__name__)


class SlackNotifier:
    """
    Sends PII-free escalation notifications to Slack when SLACK_WEBHOOK_URL is configured.
    Gracefully no-ops and never raises exceptions if unconfigured or unreachable.
    """

    def __init__(self, settings: Optional[Settings] = None, timeout_seconds: float = 5.0):
        self.settings = settings or get_settings()
        self.timeout_seconds = timeout_seconds

    @property
    def is_enabled(self) -> bool:
        return bool(self.settings.slack_webhook_url.strip())

    async def notify_escalation(
        self,
        approval_id: str,
        investigation_id: str,
        campaign_id: Optional[int],
        risk_level: str,
        action_type: str,
        summary: str,
    ) -> bool:
        if not self.is_enabled:
            return False

        safe_summary = scrub_pii(summary or "")[:300]
        camp_label = f"Campaign {campaign_id}" if campaign_id is not None else "System Global"
        payload = {
            "text": (
                f":rotating_light: *SmartDialer HITL Escalation [{risk_level}]*\n"
                f"*Scope:* {camp_label} | *Action:* `{action_type}`\n"
                f"*Approval ID:* `{approval_id}` (Investigation `{investigation_id}`)\n"
                f"*Summary:* {safe_summary}\n"
                f"_Advisory only — requires operator review in the Human Approval Queue._"
            )
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(self.settings.slack_webhook_url, json=payload)
                if resp.status_code >= 400:
                    logger.warning("Slack webhook returned HTTP %s", resp.status_code)
                    return False
                return True
        except Exception as exc:
            logger.warning("Slack notification failed (non-fatal): %s", exc)
            return False
