"""Health and readiness routes (mounted at root level)."""

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.api.dependencies import AppSettings
from app.api.schemas import DatabaseHealthResponse, HealthResponse
from app.core.database import check_database_connection

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse)
def health_check(settings: AppSettings) -> HealthResponse:
    """Basic liveness endpoint."""
    return HealthResponse(
        status="ok",
        service=settings.APP_NAME,
        environment=settings.APP_ENV,
    )


@router.get(
    "/health/db",
    response_model=DatabaseHealthResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": DatabaseHealthResponse}},
)
def database_health_check() -> JSONResponse:
    """PostgreSQL connectivity readiness check."""
    is_connected, error_type = check_database_connection()
    if is_connected:
        payload = DatabaseHealthResponse(status="ok", database="connected")
        return JSONResponse(status_code=status.HTTP_200_OK, content=payload.model_dump())

    payload = DatabaseHealthResponse(
        status="error",
        database="unavailable",
        error_type=error_type,
    )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(),
    )
