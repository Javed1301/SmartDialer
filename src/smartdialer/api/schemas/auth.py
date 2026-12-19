"""Pydantic schemas for authentication endpoints."""
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in_seconds: int
    username: str
    role: str


class UserInfoResponse(BaseModel):
    username: str
    role: str
    auth_method: str
