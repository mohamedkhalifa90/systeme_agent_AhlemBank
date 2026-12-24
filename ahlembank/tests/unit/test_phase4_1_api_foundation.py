"""Phase 4.1 unit tests — FastAPI core, router aggregation, errors, CORS, and OpenAPI."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, Query
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import get_current_user
from app.core import config
from app.core.constants import API_V1_PREFIX, APP_VERSION
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
)
from app.core.model_registry import REGISTERED_MODELS
from app.main import create_app


@pytest.fixture()
def isolated_settings(monkeypatch):
    """Ensure each test builds Settings cleanly from monkeypatched env vars."""
    config.get_settings.cache_clear()
    yield monkeypatch
    config.get_settings.cache_clear()


def test_app_startup_and_router_registration(isolated_settings) -> None:
    """FastAPI starts cleanly and exposes /health, /health/db, and /api/v1/system/status."""
    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    assert "/health" in paths
    assert "/health/db" in paths
    assert f"{API_V1_PREFIX}/system/status" in paths


def test_banking_domain_routers_configured_without_fake_endpoints() -> None:
    """All 7 banking domains expose APIRouter with expected prefix and tags.

    Accounts and Transactions implement Phase 4.2 read-only endpoints;
    remaining domains stay empty until their respective sub-phases.
    """
    expected = {
        "accounts": ("/accounts", "Accounts", True),
        "transactions": ("/transactions", "Transactions", True),
        "transfers": ("/transfers", "Transfers", True),
        "cards": ("/cards", "Cards", True),
        "disputes": ("/disputes", "Disputes", True),
        "approvals": ("/approvals", "Approvals", False),
        "audit": ("/audit", "Audit", False),
    }
    for domain, (prefix, tag, has_routes) in expected.items():
        module = __import__(f"app.banking.{domain}.router", fromlist=["router"])
        router = module.router
        assert isinstance(router, APIRouter)
        assert router.prefix == prefix
        assert router.tags == [tag]
        if has_routes:
            assert len(router.routes) > 0
        else:
            assert router.routes == []


def test_core_exceptions_are_framework_agnostic() -> None:
    """app/core/exceptions.py must not import FastAPI or Starlette."""
    exc_path = BACKEND_DIR / "app" / "core" / "exceptions.py"
    tree = ast.parse(exc_path.read_text(encoding="utf-8"))
    imported_roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert "fastapi" not in imported_roots
    assert "starlette" not in imported_roots


def test_all_15_models_still_registered() -> None:
    """Phase 4.1 must preserve all 15 SQLAlchemy models unchanged."""
    assert len(REGISTERED_MODELS) == 15


def test_health_and_system_status_endpoints(isolated_settings) -> None:
    """GET /health and GET /api/v1/system/status return clean, non-sensitive payloads."""
    isolated_settings.setenv("APP_ENV", "development")
    client = TestClient(create_app())

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    status_resp = client.get(f"{API_V1_PREFIX}/system/status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body == {
        "status": "ok",
        "service": "AhlemBank API",
        "version": APP_VERSION,
        "environment": "development",
        "api_version": "v1",
    }
    lowered_keys = {k.lower() for k in body}
    assert not (lowered_keys & {"database_url", "password", "secret", "token", "api_key"})


def test_health_db_connected_and_unavailable(monkeypatch, isolated_settings) -> None:
    """GET /health/db returns 200 when connected and 503 when unavailable."""
    from app.api.routes import health as health_module

    monkeypatch.setattr(health_module, "check_database_connection", lambda: (True, None))
    client = TestClient(create_app())
    ok_resp = client.get("/health/db")
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"status": "ok", "database": "connected", "error_type": None}

    monkeypatch.setattr(
        health_module, "check_database_connection", lambda: (False, "OperationalError")
    )
    err_resp = client.get("/health/db")
    assert err_resp.status_code == 503
    assert err_resp.json() == {
        "status": "error",
        "database": "unavailable",
        "error_type": "OperationalError",
    }


def test_centralized_error_handling(isolated_settings) -> None:
    """Domain exceptions, HTTP errors, validation errors, and 500s return ErrorResponse."""
    app = create_app()

    @app.get("/_test/not-found")
    def _not_found():
        raise NotFoundError("Account not found.")

    @app.get("/_test/conflict")
    def _conflict():
        raise ConflictError("Duplicate idempotency key.")

    @app.get("/_test/validation")
    def _validation():
        raise ValidationError("Amount must be positive.")

    @app.get("/_test/unauthorized")
    def _unauth():
        raise UnauthorizedError("Missing credentials.")

    @app.get("/_test/forbidden")
    def _forbidden():
        raise ForbiddenError("Insufficient role.")

    @app.get("/_test/unavailable")
    def _unavailable():
        raise ServiceUnavailableError("Service unavailable.")

    @app.get("/_test/query")
    def _query(limit: int = Query(ge=1)):
        return {"limit": limit}

    @app.get("/_test/boom")
    def _boom():
        raise RuntimeError("secret internal detail must not leak")

    @app.get("/_test/auth-dep")
    def _auth_dep(_user=Depends(get_current_user)):
        return {"ok": True}

    client = TestClient(app, raise_server_exceptions=False)

    cases = [
        ("/_test/not-found", 404, "NOT_FOUND"),
        ("/_test/conflict", 409, "CONFLICT"),
        ("/_test/validation", 422, "VALIDATION_ERROR"),
        ("/_test/unauthorized", 401, "UNAUTHORIZED"),
        ("/_test/forbidden", 403, "FORBIDDEN"),
        ("/_test/unavailable", 503, "SERVICE_UNAVAILABLE"),
        ("/_test/auth-dep", 401, "UNAUTHORIZED"),
        ("/does-not-exist", 404, "HTTP_404"),
    ]
    for path, expected_status, expected_code in cases:
        resp = client.get(path)
        assert resp.status_code == expected_status, f"{path} -> {resp.status_code}"
        assert resp.json()["error"]["code"] == expected_code

    bad_query = client.get("/_test/query?limit=0")
    assert bad_query.status_code == 422
    assert bad_query.json()["error"]["code"] == "REQUEST_VALIDATION_ERROR"
    assert isinstance(bad_query.json()["error"]["details"]["errors"], list)

    boom = client.get("/_test/boom")
    assert boom.status_code == 500
    assert boom.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "secret internal detail" not in boom.text


def test_openapi_docs_enabled_in_dev_and_disabled_in_prod(isolated_settings) -> None:
    """Swagger, ReDoc, and OpenAPI schema are available only in development environments."""
    isolated_settings.setenv("APP_ENV", "development")
    config.get_settings.cache_clear()
    dev_client = TestClient(create_app())
    assert dev_client.get("/docs").status_code == 200
    assert dev_client.get("/redoc").status_code == 200
    schema_resp = dev_client.get("/openapi.json")
    assert schema_resp.status_code == 200
    schema = schema_resp.json()
    assert f"{API_V1_PREFIX}/system/status" in schema["paths"]

    isolated_settings.setenv("APP_ENV", "production")
    config.get_settings.cache_clear()
    prod_client = TestClient(create_app())
    assert prod_client.get("/docs").status_code == 404
    assert prod_client.get("/redoc").status_code == 404
    assert prod_client.get("/openapi.json").status_code == 404


def test_cors_configured_from_environment(isolated_settings) -> None:
    """CORS allows configured origins and denies unlisted origins."""
    isolated_settings.setenv("ALLOWED_ORIGINS", "http://localhost:3000, http://localhost:3001")
    config.get_settings.cache_clear()
    client = TestClient(create_app())

    allowed = client.options(
        f"{API_V1_PREFIX}/system/status",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"

    denied = client.options(
        f"{API_V1_PREFIX}/system/status",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert denied.headers.get("access-control-allow-origin") is None


def test_settings_cors_fallback_and_empty_handling() -> None:
    """Settings parses blank ALLOWED_ORIGINS cleanly and falls back to frontend URLs."""
    empty = config.Settings(_env_file=None, ALLOWED_ORIGINS="")
    assert empty.cors_origins == []

    fallback = config.Settings(
        _env_file=None,
        ALLOWED_ORIGINS=None,
        CLIENT_APP_URL="http://localhost:3000",
        ADMIN_APP_URL="http://localhost:3001",
    )
    assert fallback.cors_origins == ["http://localhost:3000", "http://localhost:3001"]
