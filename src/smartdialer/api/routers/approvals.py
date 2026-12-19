"""FastAPI router for Human-in-the-Loop (HITL) escalation queue."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_approval_service, get_db_session
from smartdialer.api.schemas.approvals import (
    ApprovalDecisionRequest,
    ApprovalDetailResponse,
    ApprovalListResponse,
    ApprovalRequestResponse,
    ApprovalStatsResponse,
)
from smartdialer.application.approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalNotFoundError,
    ApprovalQueueService,
)
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles

router = APIRouter(prefix="/api/approvals", tags=["Approvals (HITL)"])

_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)
_DECIDE_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)


@router.get("", response_model=ApprovalListResponse, status_code=status.HTTP_200_OK)
async def list_approvals(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    risk_level: Optional[str] = Query(default=None),
    campaign_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
    service: ApprovalQueueService = Depends(get_approval_service),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> ApprovalListResponse:
    items, total = await service.list_approvals(
        session=session,
        status_filter=status_filter,
        risk_filter=risk_level,
        campaign_id=campaign_id,
        limit=limit,
        offset=offset,
    )
    return ApprovalListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/stats", response_model=ApprovalStatsResponse, status_code=status.HTTP_200_OK)
async def get_approval_stats(
    session: AsyncSession = Depends(get_db_session),
    service: ApprovalQueueService = Depends(get_approval_service),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> ApprovalStatsResponse:
    st = await service.get_stats(session)
    return ApprovalStatsResponse(
        pending_count=st.pending_count,
        approved_count=st.approved_count,
        rejected_count=st.rejected_count,
        auto_triaged_investigations=st.auto_triaged_investigations,
        escalated_investigations=st.escalated_investigations,
        autonomous_ratio=st.autonomous_ratio,
    )


@router.get("/{approval_id}", response_model=ApprovalDetailResponse, status_code=status.HTTP_200_OK)
async def get_approval_detail(
    approval_id: str,
    session: AsyncSession = Depends(get_db_session),
    service: ApprovalQueueService = Depends(get_approval_service),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> ApprovalDetailResponse:
    try:
        approval, inv = await service.get_approval_detail(session, approval_id)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return ApprovalDetailResponse(
        approval=ApprovalRequestResponse.model_validate(approval),
        investigation_summary=inv.summary if inv else None,
        investigation_mode=inv.mode if inv else None,
        langfuse_trace_id=inv.langfuse_trace_id if inv else None,
    )


@router.post("/{approval_id}/approve", response_model=ApprovalRequestResponse, status_code=status.HTTP_200_OK)
async def approve_request(
    approval_id: str,
    body: ApprovalDecisionRequest,
    session: AsyncSession = Depends(get_db_session),
    service: ApprovalQueueService = Depends(get_approval_service),
    user: AuthenticatedUser = Depends(_DECIDE_ROLES),
) -> ApprovalRequestResponse:
    try:
        updated = await service.decide(
            session=session,
            approval_id=approval_id,
            approved=True,
            decided_by=user.username,
            decision_note=body.decision_note,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ApprovalAlreadyDecidedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ApprovalRequestResponse.model_validate(updated)


@router.post("/{approval_id}/reject", response_model=ApprovalRequestResponse, status_code=status.HTTP_200_OK)
async def reject_request(
    approval_id: str,
    body: ApprovalDecisionRequest,
    session: AsyncSession = Depends(get_db_session),
    service: ApprovalQueueService = Depends(get_approval_service),
    user: AuthenticatedUser = Depends(_DECIDE_ROLES),
) -> ApprovalRequestResponse:
    try:
        updated = await service.decide(
            session=session,
            approval_id=approval_id,
            approved=False,
            decided_by=user.username,
            decision_note=body.decision_note,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ApprovalAlreadyDecidedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return ApprovalRequestResponse.model_validate(updated)
