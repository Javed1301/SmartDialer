"""Live call activity router (read-only, paginated, PII-masked)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_db_session
from smartdialer.api.schemas.call import CallActivityResponse, CallListResponse
from smartdialer.core.security import AuthenticatedUser, UserRole, mask_name, mask_phone_number, require_roles
from smartdialer.domain.models import Borrower, CallRecord

router = APIRouter(prefix="/api/calls", tags=["Calls"])

_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


def _to_response(call: CallRecord, borrower: Optional[Borrower]) -> CallActivityResponse:
    return CallActivityResponse(
        id=call.id,
        campaign_id=call.campaign_id,
        agent_id=call.agent_id,
        borrower_id=call.borrower_id,
        borrower_name_masked=mask_name(borrower.name) if borrower else "***",
        borrower_phone_masked=mask_phone_number(borrower.phone_number) if borrower else "***",
        borrower_attempt_count=borrower.attempt_count if borrower else 0,
        provider_name=call.provider_name,
        provider_call_id=call.provider_call_id,
        status=call.status,
        failure_reason=call.failure_reason,
        dispatched_at=call.dispatched_at,
        initiated_at=call.initiated_at,
        answered_at=call.answered_at,
        completed_at=call.completed_at,
        created_at=call.created_at,
        updated_at=call.updated_at,
    )


@router.get("", response_model=CallListResponse, status_code=status.HTTP_200_OK)
async def list_calls(
    campaign_id: Optional[int] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> CallListResponse:
    """List recent call records with masked borrower PII and pagination."""
    conditions = []
    if campaign_id is not None:
        conditions.append(CallRecord.campaign_id == campaign_id)
    if status_filter is not None:
        conditions.append(CallRecord.status == status_filter.strip().upper())

    count_query = select(func.count(CallRecord.id))
    data_query = (
        select(CallRecord, Borrower)
        .outerjoin(Borrower, CallRecord.borrower_id == Borrower.id)
        .order_by(CallRecord.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if conditions:
        count_query = count_query.where(*conditions)
        data_query = data_query.where(*conditions)

    total = (await session.execute(count_query)).scalar_one()
    rows = (await session.execute(data_query)).all()

    return CallListResponse(
        items=[_to_response(call, borrower) for call, borrower in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{call_id}", response_model=CallActivityResponse, status_code=status.HTTP_200_OK)
async def get_call(
    call_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> CallActivityResponse:
    """Fetch a single call record with masked borrower PII."""
    row = (
        await session.execute(
            select(CallRecord, Borrower)
            .outerjoin(Borrower, CallRecord.borrower_id == Borrower.id)
            .where(CallRecord.id == call_id)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Call {call_id} not found.",
        )
    call, borrower = row
    return _to_response(call, borrower)
