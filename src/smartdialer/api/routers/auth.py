"""Authentication router issuing HS256 JWT tokens for RBAC access."""
from fastapi import APIRouter, Depends, HTTPException, status

from smartdialer.api.schemas.auth import LoginRequest, TokenResponse, UserInfoResponse
from smartdialer.core.config import Settings, get_settings
from smartdialer.core.security import (
    AuthenticatedUser,
    authenticate_credentials,
    create_access_token,
    get_current_user,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/token", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def issue_token(
    login: LoginRequest,
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    """Authenticate username/password and return a signed HS256 JWT bearer token."""
    user = authenticate_credentials(login.username, login.password, settings)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(
        username=user.username,
        role=user.role,
        secret=settings.jwt_secret,
        expires_minutes=settings.jwt_expires_minutes,
    )
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in_seconds=settings.jwt_expires_minutes * 60,
        username=user.username,
        role=user.role.value,
    )


@router.get("/me", response_model=UserInfoResponse, status_code=status.HTTP_200_OK)
async def get_me(user: AuthenticatedUser = Depends(get_current_user)) -> UserInfoResponse:
    """Return the currently authenticated user identity and role."""
    return UserInfoResponse(
        username=user.username,
        role=user.role.value,
        auth_method=user.auth_method,
    )
