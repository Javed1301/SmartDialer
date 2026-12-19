"""Borrower management router with RBAC and default PII masking."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_db_session
from smartdialer.api.schemas.borrower import BorrowerCreate, BorrowerResponse
from smartdialer.core.security import (
    AuthenticatedUser,
    UserRole,
    mask_name,
    mask_phone_number,
    require_roles,
)
from smartdialer.domain.enums import BorrowerStatus
from smartdialer.domain.models import Borrower, Campaign

router = APIRouter(prefix="/api/borrowers", tags=["Borrowers"])

_WRITE_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)
_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


def _to_masked_response(borrower: Borrower) -> BorrowerResponse:
    return BorrowerResponse(
        id=borrower.id,
        campaign_id=borrower.campaign_id,
        name=mask_name(borrower.name),
        phone_number=mask_phone_number(borrower.phone_number),
        status=BorrowerStatus(borrower.status),
        attempt_count=borrower.attempt_count,
        last_attempt_at=borrower.last_attempt_at,
        cooldown_until=borrower.cooldown_until,
        reserved_until=borrower.reserved_until,
        version=borrower.version,
        created_at=borrower.created_at,
        updated_at=borrower.updated_at,
    )


@router.post("", response_model=BorrowerResponse, status_code=status.HTTP_201_CREATED)
async def create_borrower(
    borrower_in: BorrowerCreate,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> BorrowerResponse:
    """Register a new debtor borrower candidate for dialing (response PII-masked)."""
    campaign = (
        await session.execute(
            select(Campaign).where(Campaign.id == borrower_in.campaign_id)
        )
    ).scalar_one_or_none()
    if not campaign:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Campaign {borrower_in.campaign_id} does not exist.",
        )

    borrower = Borrower(
        campaign_id=borrower_in.campaign_id,
        name=borrower_in.name,
        phone_number=borrower_in.phone_number,
        status=BorrowerStatus.PENDING.value,
        attempt_count=0,
        version=1,
    )
    session.add(borrower)
    await session.commit()
    await session.refresh(borrower)
    return _to_masked_response(borrower)


@router.get("", response_model=List[BorrowerResponse])
async def list_borrowers(
    campaign_id: Optional[int] = None,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> List[BorrowerResponse]:
    """List borrowers (PII-masked), optionally filtered by campaign."""
    query = select(Borrower)
    if campaign_id is not None:
        query = query.where(Borrower.campaign_id == campaign_id)
    query = query.order_by(Borrower.id.asc())
    result = await session.execute(query)
    return [_to_masked_response(b) for b in result.scalars().all()]


@router.get("/{borrower_id}", response_model=BorrowerResponse)
async def get_borrower(
    borrower_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> BorrowerResponse:
    """Get borrower by ID (PII-masked)."""
    borrower = (
        await session.execute(select(Borrower).where(Borrower.id == borrower_id))
    ).scalar_one_or_none()
    if not borrower:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Borrower {borrower_id} not found.",
        )
    return _to_masked_response(borrower)
