"""Shared Pydantic schemas for API responses and error envelopes."""

from typing import Any

from pydantic import BaseModel, ConfigDict


class ApiSchema(BaseModel):
    """Base Pydantic schema enforcing clean ORM/DTO boundaries."""

    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)


class ErrorDetail(BaseModel):
    """Structured error payload returned by centralized exception handlers."""

    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    """Standard error response envelope for all HTTP errors."""

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Basic liveness endpoint response."""

    status: str
    service: str
    environment: str


class DatabaseHealthResponse(BaseModel):
    """PostgreSQL connectivity readiness response."""

    status: str
    database: str
    error_type: str | None = None


class SystemStatusResponse(BaseModel):
    """Non-sensitive API status response for GET /api/v1/system/status."""

    status: str
    service: str
    version: str
    environment: str
    api_version: str
