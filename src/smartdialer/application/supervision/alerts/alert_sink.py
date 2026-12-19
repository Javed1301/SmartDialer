"""Alert sink abstraction and idempotent persistence implementations."""
from abc import ABC, abstractmethod
import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple
from datetime import datetime, timezone

from sqlalchemy import select, update, and_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.application.supervision.alerts.models import (
    AnomalyAlert,
    AnomalyType,
    AlertSeverity,
    AlertStatus,
)
from smartdialer.domain.models.supervision import SupervisoryAlertRecord

logger = logging.getLogger(__name__)


class IAlertSink(ABC):
    """Abstract interface for receiving and querying supervisory alerts."""

    @abstractmethod
    async def emit_alert(self, alert: AnomalyAlert) -> bool:
        """
        Record or refresh an active anomaly alert idempotently.
        Returns True if successful, False if persistence failed.
        """
        pass

    @abstractmethod
    async def get_active_alerts(
        self,
        campaign_id: Optional[int] = None,
    ) -> List[AnomalyAlert]:
        """Retrieve all currently active alerts, optionally filtered by campaign."""
        pass

    @abstractmethod
    async def resolve_alert(self, alert_id: str) -> bool:
        """Mark an active alert as RESOLVED."""
        pass


class InMemoryAlertSink(IAlertSink):
    """
    In-memory alert sink for unit testing and local benchmarking.
    Guarantees strict idempotency on (campaign_id, anomaly_type).
    """
    def __init__(self):
        # Key: (campaign_id, anomaly_type) -> AnomalyAlert
        self._active_alerts: Dict[Tuple[Optional[int], AnomalyType], AnomalyAlert] = {}
        self._historical_alerts: List[AnomalyAlert] = []

    async def emit_alert(self, alert: AnomalyAlert) -> bool:
        key = (alert.campaign_id, alert.anomaly_type)
        if key in self._active_alerts:
            # Idempotent refresh: preserve original alert_id, update evidence and detected_at
            existing = self._active_alerts[key]
            refreshed = AnomalyAlert(
                alert_id=existing.alert_id,
                campaign_id=existing.campaign_id,
                source_agent=alert.source_agent,
                anomaly_type=existing.anomaly_type,
                severity=alert.severity,
                summary=alert.summary,
                evidence=alert.evidence,
                detected_at=alert.detected_at,
                correlation_id=alert.correlation_id,
                status=AlertStatus.ACTIVE,
            )
            self._active_alerts[key] = refreshed
        else:
            self._active_alerts[key] = alert
        return True

    async def get_active_alerts(
        self,
        campaign_id: Optional[int] = None,
    ) -> List[AnomalyAlert]:
        alerts = list(self._active_alerts.values())
        if campaign_id is not None:
            alerts = [a for a in alerts if a.campaign_id == campaign_id]
        return alerts

    async def resolve_alert(self, alert_id: str) -> bool:
        for key, alert in list(self._active_alerts.items()):
            if alert.alert_id == alert_id:
                resolved = AnomalyAlert(
                    alert_id=alert.alert_id,
                    campaign_id=alert.campaign_id,
                    source_agent=alert.source_agent,
                    anomaly_type=alert.anomaly_type,
                    severity=alert.severity,
                    summary=alert.summary,
                    evidence=alert.evidence,
                    detected_at=alert.detected_at,
                    correlation_id=alert.correlation_id,
                    status=AlertStatus.RESOLVED,
                    resolved_at=datetime.now(timezone.utc),
                )
                del self._active_alerts[key]
                self._historical_alerts.append(resolved)
                return True
        return False

    def clear(self) -> None:
        """Clear all active and historical alerts."""
        self._active_alerts.clear()
        self._historical_alerts.clear()


class DatabaseAlertSink(IAlertSink):
    """
    Persistent, database-backed alert sink using SQLAlchemy.
    Guarantees idempotency on (campaign_id, anomaly_type) while status='ACTIVE'.
    Failure-isolated: persistence errors are logged and returned as False without raising.
    """
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self._session_factory = session_factory

    async def emit_alert(self, alert: AnomalyAlert) -> bool:
        try:
            async with self._session_factory() as session:
                # 1. Check if active alert already exists for this (campaign_id, anomaly_type)
                conditions = [
                    SupervisoryAlertRecord.anomaly_type == alert.anomaly_type.value,
                    SupervisoryAlertRecord.status == AlertStatus.ACTIVE.value,
                ]
                if alert.campaign_id is not None:
                    conditions.append(SupervisoryAlertRecord.campaign_id == alert.campaign_id)
                else:
                    conditions.append(SupervisoryAlertRecord.campaign_id.is_(None))

                stmt = select(SupervisoryAlertRecord).where(and_(*conditions))
                res = await session.execute(stmt)
                existing = res.scalar_one_or_none()

                if existing:
                    # Idempotent refresh: update timestamp, summary, severity, and evidence
                    existing.detected_at = alert.detected_at
                    existing.summary = alert.summary
                    existing.severity = alert.severity.value
                    existing.evidence = json.dumps(alert.evidence)
                    existing.correlation_id = alert.correlation_id
                    await session.commit()
                else:
                    # Create new active alert record
                    rec = SupervisoryAlertRecord(
                        alert_id=alert.alert_id,
                        campaign_id=alert.campaign_id,
                        source_agent=alert.source_agent,
                        anomaly_type=alert.anomaly_type.value,
                        severity=alert.severity.value,
                        summary=alert.summary,
                        evidence=json.dumps(alert.evidence),
                        detected_at=alert.detected_at,
                        correlation_id=alert.correlation_id,
                        status=AlertStatus.ACTIVE.value,
                    )
                    session.add(rec)
                    await session.commit()
            return True
        except Exception as e:
            logger.error(f"Failed to persist supervisory alert {alert.alert_id}: {e}", exc_info=True)
            return False

    async def get_active_alerts(
        self,
        campaign_id: Optional[int] = None,
    ) -> List[AnomalyAlert]:
        try:
            async with self._session_factory() as session:
                conditions = [SupervisoryAlertRecord.status == AlertStatus.ACTIVE.value]
                if campaign_id is not None:
                    conditions.append(SupervisoryAlertRecord.campaign_id == campaign_id)

                stmt = select(SupervisoryAlertRecord).where(and_(*conditions)).order_by(
                    SupervisoryAlertRecord.detected_at.desc()
                )
                res = await session.execute(stmt)
                records = res.scalars().all()

                alerts: List[AnomalyAlert] = []
                for rec in records:
                    try:
                        ev_dict = json.loads(rec.evidence)
                    except Exception:
                        ev_dict = {"raw": rec.evidence}

                    alerts.append(
                        AnomalyAlert(
                            alert_id=rec.alert_id,
                            campaign_id=rec.campaign_id,
                            source_agent=rec.source_agent,
                            anomaly_type=AnomalyType(rec.anomaly_type),
                            severity=AlertSeverity(rec.severity),
                            summary=rec.summary,
                            evidence=ev_dict,
                            detected_at=rec.detected_at,
                            correlation_id=rec.correlation_id,
                            status=AlertStatus(rec.status),
                            resolved_at=rec.resolved_at,
                        )
                    )
                return alerts
        except Exception as e:
            logger.error(f"Failed to query active supervisory alerts: {e}", exc_info=True)
            return []

    async def resolve_alert(self, alert_id: str) -> bool:
        try:
            async with self._session_factory() as session:
                now = datetime.now(timezone.utc)
                stmt = (
                    update(SupervisoryAlertRecord)
                    .where(
                        SupervisoryAlertRecord.alert_id == alert_id,
                        SupervisoryAlertRecord.status == AlertStatus.ACTIVE.value,
                    )
                    .values(status=AlertStatus.RESOLVED.value, resolved_at=now)
                )
                res = await session.execute(stmt)
                await session.commit()
                return (res.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"Failed to resolve supervisory alert {alert_id}: {e}", exc_info=True)
            return False
