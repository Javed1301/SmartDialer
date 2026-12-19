"""Authentication (HS256 JWT + optional API key), RBAC roles, and PII masking helpers."""
import base64
from dataclasses import dataclass
from enum import Enum
import hashlib
import hmac
import json
import time
from typing import Any, Callable, Dict, Optional

from fastapi import Depends, HTTPException, Header, status

from smartdialer.core.config import Settings, get_settings


class UserRole(str, Enum):
    ADMIN = "admin"
    SUPERVISOR = "supervisor"
    VIEWER = "viewer"


@dataclass(frozen=True)
class AuthenticatedUser:
    username: str
    role: UserRole
    auth_method: str = "jwt"  # jwt | api_key


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(
    username: str,
    role: UserRole,
    secret: str,
    expires_minutes: int = 480,
) -> str:
    """Create a signed RFC 7519 HS256 JWT without external dependencies."""
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": username,
        "role": role.value,
        "iat": now,
        "exp": now + max(60, expires_minutes * 60),
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str, secret: str) -> Dict[str, Any]:
    """Verify signature, algorithm, and expiration of an HS256 JWT."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed JWT token")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid JWT header") from exc

    if header.get("alg") != "HS256":
        raise ValueError("Unsupported JWT algorithm")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError("Invalid JWT signature encoding") from exc

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise ValueError("Invalid JWT signature")

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid JWT payload") from exc

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or int(time.time()) >= int(exp):
        raise ValueError("JWT token expired")

    if not payload.get("sub") or payload.get("role") not in {r.value for r in UserRole}:
        raise ValueError("JWT missing required claims")

    return payload


def authenticate_credentials(username: str, password: str, settings: Settings) -> Optional[AuthenticatedUser]:
    """Validate username/password against configured accounts using constant-time comparison."""
    accounts = [
        (settings.admin_username, settings.admin_password, UserRole.ADMIN),
        (settings.supervisor_username, settings.supervisor_password, UserRole.SUPERVISOR),
        (settings.viewer_username, settings.viewer_password, UserRole.VIEWER),
    ]
    for expected_user, expected_pass, role in accounts:
        user_ok = hmac.compare_digest(username.encode("utf-8"), expected_user.encode("utf-8"))
        pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_pass.encode("utf-8"))
        if user_ok and pass_ok:
            return AuthenticatedUser(username=expected_user, role=role, auth_method="jwt")
    return None


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    """Resolve authenticated user from Authorization Bearer JWT or X-API-Key header."""
    # 1. Optional machine-to-machine API key
    if x_api_key and settings.api_key_admin:
        if hmac.compare_digest(x_api_key.encode("utf-8"), settings.api_key_admin.encode("utf-8")):
            return AuthenticatedUser(username="api-key-admin", role=UserRole.ADMIN, auth_method="api_key")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key.",
        )

    # 2. Bearer JWT
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        try:
            payload = decode_access_token(token, settings.jwt_secret)
            return AuthenticatedUser(
                username=str(payload["sub"]),
                role=UserRole(payload["role"]),
                auth_method="jwt",
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid authentication token: {exc}",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_roles(*allowed_roles: UserRole) -> Callable[..., AuthenticatedUser]:
    """FastAPI dependency enforcing RBAC role membership."""
    allowed = set(allowed_roles)

    def _checker(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role.value}' is not authorized for this operation.",
            )
        return user

    return _checker


def mask_phone_number(phone: str) -> str:
    """Mask borrower phone number leaving only the last 4 digits visible."""
    if not phone:
        return "***"
    digits = [c for c in phone if c.isdigit()]
    if len(digits) <= 4:
        return "*" * len(phone)
    last4 = "".join(digits[-4:])
    return f"***-***-{last4}"


def mask_name(name: str) -> str:
    """Mask borrower full name leaving only the first letter of each token."""
    if not name:
        return "***"
    parts = name.strip().split()
    masked = []
    for part in parts:
        if len(part) <= 1:
            masked.append("*")
        else:
            masked.append(f"{part[0]}{'*' * min(len(part) - 1, 3)}")
    return " ".join(masked)
