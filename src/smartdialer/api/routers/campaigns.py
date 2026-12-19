"""Campaign management router."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.api.dependencies import get_db_session
from smartdialer.api.schemas.campaign import CampaignCreate, CampaignResponse
from smartdialer.core.security import AuthenticatedUser, UserRole, require_roles
from smartdialer.domain.enums import CampaignStatus
from smartdialer.domain.models import Campaign

router = APIRouter(prefix="/api/campaigns", tags=["Campaigns"])

_WRITE_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR)
_READ_ROLES = require_roles(UserRole.ADMIN, UserRole.SUPERVISOR, UserRole.VIEWER)


@router.post("", response_model=CampaignResponse, status_code=status.HTTP_201_CREATED)
async def create_campaign(
    campaign_in: CampaignCreate,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> Campaign:
    """Create a new outbound campaign."""
    # Check if name already exists
    existing = (
        await session.execute(
            select(Campaign).where(Campaign.name == campaign_in.name)
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Campaign with name '{campaign_in.name}' already exists.",
        )

    campaign = Campaign(
        name=campaign_in.name,
        status=CampaignStatus.ACTIVE.value,
        dialing_mode=campaign_in.dialing_mode.value,
        max_concurrent_calls=campaign_in.max_concurrent_calls,
        target_abandonment_rate=campaign_in.target_abandonment_rate,
        max_attempts_per_borrower=campaign_in.max_attempts_per_borrower,
        cooldown_period_seconds=campaign_in.cooldown_period_seconds,
        provider_name=campaign_in.provider_name or "mock_a",
        version=1,
    )
    session.add(campaign)
    await session.commit()
    await session.refresh(campaign)
    return campaign


@router.get("", response_model=List[CampaignResponse])
async def list_campaigns(
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> List[Campaign]:
    """List all campaigns."""
    result = await session.execute(select(Campaign).order_by(Campaign.id.asc()))
    return list(result.scalars().all())


@router.get("/{campaign_id}", response_model=CampaignResponse)
async def get_campaign(
    campaign_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_READ_ROLES),
) -> Campaign:
    """Get campaign by ID."""
    campaign = (
        await session.execute(select(Campaign).where(Campaign.id == campaign_id))
    ).scalar_one_or_none()
    if not campaign:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Campaign {campaign_id} not found.",
        )
    return campaign


@router.post("/{campaign_id}/pause", response_model=CampaignResponse)
async def pause_campaign(
    campaign_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> Campaign:
    """Pause an active campaign."""
    campaign = (
        await session.execute(select(Campaign).where(Campaign.id == campaign_id))
    ).scalar_one_or_none()
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campaign not found")

    campaign.status = CampaignStatus.PAUSED.value
    campaign.version += 1
    await session.commit()
    await session.refresh(campaign)
    return campaign


@router.post("/{campaign_id}/resume", response_model=CampaignResponse)
async def resume_campaign(
    campaign_id: int,
    session: AsyncSession = Depends(get_db_session),
    _user: AuthenticatedUser = Depends(_WRITE_ROLES),
) -> Campaign:
    """Resume a paused campaign."""
    campaign = (
        await session.execute(select(Campaign).where(Campaign.id == campaign_id))
    ).scalar_one_or_none()
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campaign not found")

    campaign.status = CampaignStatus.ACTIVE.value
    campaign.version += 1
    await session.commit()
    await session.refresh(campaign)
    return campaign
