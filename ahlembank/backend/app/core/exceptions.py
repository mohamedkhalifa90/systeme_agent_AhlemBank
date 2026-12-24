"""Domain and application exception hierarchy (framework-agnostic).

Services raise these exceptions without depending on FastAPI or HTTP concepts.
The API layer maps them to HTTP status codes in app/api/error_handlers.py.
"""

from typing import Any


class AppException(Exception):
    """Base exception for expected application and domain errors."""

    code: str = "APP_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = details


class NotFoundError(AppException):
    """Raised when a requested resource does not exist."""

    code = "NOT_FOUND"


class ConflictError(AppException):
    """Raised when an operation conflicts with existing state or uniqueness rules."""

    code = "CONFLICT"


class ValidationError(AppException):
    """Raised when domain input or a business rule check fails."""

    code = "VALIDATION_ERROR"


class UnauthorizedError(AppException):
    """Raised when authentication credentials are missing or invalid."""

    code = "UNAUTHORIZED"


class ForbiddenError(AppException):
    """Raised when an authenticated actor lacks permission for an action."""

    code = "FORBIDDEN"


class RateLimitError(AppException):
    """Raised when an actor exceeds an allowed rate of operations."""

    code = "RATE_LIMITED"


class ServiceUnavailableError(AppException):
    """Raised when a required backing dependency is temporarily unavailable."""

    code = "SERVICE_UNAVAILABLE"
