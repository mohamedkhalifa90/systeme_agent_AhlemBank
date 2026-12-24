"""Phase 4.1 integration tests — live FastAPI + PostgreSQL readiness check (read-only).

Verifies GET /health/db returns HTTP 200 against a configured PostgreSQL database
without modifying any data. Skipped when DATABASE_URL / TEST_DATABASE_URL is unset.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core import config, database
from app.main import create_app

LIVE_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not LIVE_DB_URL,
    reason="TEST_DATABASE_URL / DATABASE_URL not set; skipping live DB readiness test.",
)


def test_health_db_live_postgres(monkeypatch) -> None:
    """GET /health/db returns 200 OK using a read-only SELECT 1 against PostgreSQL."""
    monkeypatch.setenv("DATABASE_URL", LIVE_DB_URL)
    config.get_settings.cache_clear()
    database.reset_engine()
    try:
        client = TestClient(create_app())
        response = client.get("/health/db")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "database": "connected", "error_type": None}
    finally:
        config.get_settings.cache_clear()
        database.reset_engine()
