"""System status routes mounted under /api/v1/system."""

from fastapi import APIRouter

from app.api.dependencies import AppSettings
from app.api.schemas import SystemStatusResponse
from app.core.constants import API_VERSION

router = APIRouter(prefix="/system", tags=["System"])


@router.get("/status", response_model=SystemStatusResponse)
def system_status(settings: AppSettings) -> SystemStatusResponse:
    """Return non-sensitive API status and version information."""
    return SystemStatusResponse(
        status="ok",
        service=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
        api_version=API_VERSION,
    )
