"""LangFuse observability wrapper with graceful no-op degradation."""
import logging
import uuid
from typing import Any, Dict, Optional

from smartdialer.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class LangfuseTracer:
    """
    Wraps LangFuse trace, span, and human feedback logging.
    Never raises exceptions if LangFuse credentials are missing or Cloud is unreachable.
    """

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self._client: Optional[Any] = None
        self._enabled: bool = bool(
            self.settings.langfuse_public_key and self.settings.langfuse_secret_key
        )
        if self._enabled:
            try:
                from langfuse import Langfuse

                self._client = Langfuse(
                    public_key=self.settings.langfuse_public_key,
                    secret_key=self.settings.langfuse_secret_key,
                    host=self.settings.langfuse_host,
                )
            except Exception as exc:
                logger.warning("LangFuse initialization failed (disabling tracing): %s", exc)
                self._enabled = False
                self._client = None

    @property
    def is_enabled(self) -> bool:
        return self._enabled and self._client is not None

    def start_trace(
        self,
        name: str,
        correlation_id: str,
        campaign_id: Optional[int],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> tuple[str, Optional[Any]]:
        trace_id = f"lf_{correlation_id}_{uuid.uuid4().hex[:8]}"
        if not self.is_enabled or self._client is None:
            return trace_id, None
        try:
            trace = self._client.trace(
                id=trace_id,
                name=name,
                session_id=f"campaign_{campaign_id}" if campaign_id is not None else "system",
                metadata=metadata or {},
            )
            return trace_id, trace
        except Exception as exc:
            logger.warning("LangFuse start_trace failed (non-fatal): %s", exc)
            return trace_id, None

    def record_span(
        self,
        trace_obj: Optional[Any],
        name: str,
        input_data: Optional[Dict[str, Any]] = None,
        output_data: Optional[Dict[str, Any]] = None,
        level: str = "DEFAULT",
    ) -> None:
        if trace_obj is None:
            return
        try:
            trace_obj.span(
                name=name,
                input=input_data or {},
                output=output_data or {},
                level=level,
            )
        except Exception as exc:
            logger.warning("LangFuse record_span failed (non-fatal): %s", exc)

    def record_generation(
        self,
        trace_obj: Optional[Any],
        model: str,
        input_data: Any,
        output_data: Any,
        usage: Optional[Dict[str, int]] = None,
    ) -> None:
        if trace_obj is None:
            return
        try:
            trace_obj.generation(
                name="synthesize_investigation",
                model=model,
                input=input_data,
                output=output_data,
                usage=usage or {},
            )
        except Exception as exc:
            logger.warning("LangFuse record_generation failed (non-fatal): %s", exc)

    def flush(self) -> None:
        if not self.is_enabled or self._client is None:
            return
        try:
            self._client.flush()
        except Exception as exc:
            logger.warning("LangFuse flush failed (non-fatal): %s", exc)

    def record_feedback(
        self,
        trace_id: Optional[str],
        score: float,
        comment: Optional[str] = None,
        name: str = "human_approval",
    ) -> bool:
        """Record human approval/rejection feedback score (1.0=approved, 0.0=rejected)."""
        if not trace_id or not self.is_enabled or self._client is None:
            return False
        try:
            self._client.score(
                trace_id=trace_id,
                name=name,
                value=float(score),
                comment=comment or "",
            )
            self._client.flush()
            return True
        except Exception as exc:
            logger.warning("LangFuse record_feedback failed (non-fatal): %s", exc)
            return False
