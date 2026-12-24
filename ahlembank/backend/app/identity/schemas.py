"""Pydantic schemas for the authentication API (Phase 4.6)."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.api.schemas import ApiSchema


class LoginRequest(BaseModel):
    """Credential payload for POST /auth/login.

    Plain BaseModel (not ApiSchema) so passwords are never whitespace-stripped.
    """

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class TokenResponse(ApiSchema):
    """Issued access/refresh token pair."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str


class RefreshRequest(BaseModel):
    """Opaque refresh token payload for POST /auth/refresh and /auth/logout."""

    refresh_token: str = Field(min_length=1, max_length=512)
