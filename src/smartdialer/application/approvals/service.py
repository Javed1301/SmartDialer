"""Human-in-the-Loop (HITL) Approval Queue service with atomic CAS & LangFuse feedback."""
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smartdialer.agentic.langfuse_tracer import LangfuseTracer
from smartdialer.domain.models.agentic import AgentInvestigationRecord, ApprovalRequestRecord

logger = logging.getLogger(__name__)


class ApprovalNotFoundError(Exception):
    pass


class ApprovalAlreadyDecidedError(Exception):
    pass


@dataclass(frozen=True)
class ApprovalStats:
    pending_count: int
    approved_count: int
    rejected_count: int
    auto_triaged_investigations: int
    escalated_investigations: int
    autonomous_ratio: float


class ApprovalQueueService:
    """
    Manages persistent HITL escalation approvals with atomic CAS decision locking,
    audit trail persistence, and LangFuse human-feedback scoring.
    Never bypasses SafetyController or dispatches calls directly.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        tracer: Optional[LangfuseTracer] = None,
    ):
        self.session_factory = session_factory
        self.tracer = tracer

    async def list_approvals(
        self,
        session: AsyncSession,
        status_filter: Optional[str] = None,
        risk_filter: Optional[str] = None,
        campaign_id: Optional[int] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[ApprovalRequestRecord], int]:
        conditions = []
        if status_filter:
            conditions.append(ApprovalRequestRecord.status == status_filter.strip().upper())
        if risk_filter:
            conditions.append(ApprovalRequestRecord.risk_level == risk_filter.strip().upper())
        if campaign_id is not None:
            conditions.append(ApprovalRequestRecord.campaign_id == campaign_id)

        count_q = select(func.count(ApprovalRequestRecord.id))
        data_q = (
            select(ApprovalRequestRecord)
            .order_by(ApprovalRequestRecord.id.desc())
            .limit(limit)
            .offset(offset)
        )
        if conditions:
            count_q = count_q.where(*conditions)
            data_q = data_q.where(*conditions)

        total = (await session.execute(count_q)).scalar_one()
        items = list((await session.execute(data_q)).scalars().all())
        return items, total

    async def get_approval_detail(
        self, session: AsyncSession, approval_id: str
    ) -> Tuple[ApprovalRequestRecord, Optional[AgentInvestigationRecord]]:
        approval = (
            await session.execute(
                select(ApprovalRequestRecord).where(ApprovalRequestRecord.approval_id == approval_id)
            )
        ).scalar_one_or_none()
        if approval is None:
            raise ApprovalNotFoundError(f"Approval '{approval_id}' not found.")

        investigation = (
            await session.execute(
                select(AgentInvestigationRecord).where(
                    AgentInvestigationRecord.investigation_id == approval.investigation_id
                )
            )
        ).scalar_one_or_none()
        return approval, investigation

    async def decide(
        self,
        session: AsyncSession,
        approval_id: str,
        approved: bool,
        decided_by: str,
        decision_note: Optional[str] = None,
    ) -> ApprovalRequestRecord:
        """Atomically transition PENDING -> APPROVED | REJECTED and emit LangFuse feedback."""
        new_status = "APPROVED" if approved else "REJECTED"
        score = 1.0 if approved else 0.0
        now = datetime.now(timezone.utc)

        existing = (
            await session.execute(
                select(ApprovalRequestRecord).where(ApprovalRequestRecord.approval_id == approval_id)
            )
        ).scalar_one_or_none()
        if existing is None:
            raise ApprovalNotFoundError(f"Approval '{approval_id}' not found.")
        existing_status = existing.status

        res = await session.execute(
            update(ApprovalRequestRecord)
            .where(
                ApprovalRequestRecord.approval_id == approval_id,
                ApprovalRequestRecord.status == "PENDING",
            )
            .values(
                status=new_status,
                decided_by=decided_by,
                decision_note=decision_note or "",
                decided_at=now,
                feedback_score=score,
            )
        )
        if res.rowcount == 0:
            await session.rollback()
            raise ApprovalAlreadyDecidedError(
                f"Approval '{approval_id}' was already decided (current status: {existing_status})."
            )

        await session.commit()

        updated = (
            await session.execute(
                select(ApprovalRequestRecord).where(ApprovalRequestRecord.approval_id == approval_id)
            )
        ).scalar_one()

        # Emit human feedback score to LangFuse trace (non-fatal if unconfigured)
        if self.tracer is not None:
            inv = (
                await session.execute(
                    select(AgentInvestigationRecord).where(
                        AgentInvestigationRecord.investigation_id == updated.investigation_id
                    )
                )
            ).scalar_one_or_none()
            if inv and inv.langfuse_trace_id:
                self.tracer.record_feedback(
                    trace_id=inv.langfuse_trace_id,
                    score=score,
                    comment=f"{new_status} by {decided_by}: {decision_note or ''}".strip(),
                )

        return updated

    async def get_stats(self, session: AsyncSession) -> ApprovalStats:
        pending = (
            await session.execute(
                select(func.count(ApprovalRequestRecord.id)).where(ApprovalRequestRecord.status == "PENDING")
            )
        ).scalar_one()
        approved = (
            await session.execute(
                select(func.count(ApprovalRequestRecord.id)).where(ApprovalRequestRecord.status == "APPROVED")
            )
        ).scalar_one()
        rejected = (
            await session.execute(
                select(func.count(ApprovalRequestRecord.id)).where(ApprovalRequestRecord.status == "REJECTED")
            )
        ).scalar_one()
        auto_cnt = (
            await session.execute(
                select(func.count(AgentInvestigationRecord.id)).where(
                    AgentInvestigationRecord.disposition == "AUTO_TRIAGED"
                )
            )
        ).scalar_one()
        esc_cnt = (
            await session.execute(
                select(func.count(AgentInvestigationRecord.id)).where(
                    AgentInvestigationRecord.disposition == "ESCALATED_HITL"
                )
            )
        ).scalar_one()
        total_inv = auto_cnt + esc_cnt
        ratio = round(auto_cnt / total_inv, 4) if total_inv > 0 else 1.0
        return ApprovalStats(
            pending_count=pending,
            approved_count=approved,
            rejected_count=rejected,
            auto_triaged_investigations=auto_cnt,
            escalated_investigations=esc_cnt,
            autonomous_ratio=ratio,
        )
