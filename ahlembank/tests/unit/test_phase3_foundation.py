"""Phase 3 unit tests — model metadata, constraints, DDL, and FastAPI foundation.

These tests run without requiring a live PostgreSQL instance.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import CheckConstraint, Numeric, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings
from app.core.database import Base
from app.core.model_registry import REGISTERED_MODELS
from app.main import create_app


EXPECTED_TABLES = {
    "roles",
    "users",
    "customers",
    "refresh_tokens",
    "accounts",
    "beneficiaries",
    "transfers",
    "transactions",
    "cards",
    "card_requests",
    "disputes",
    "approvals",
    "conversations",
    "messages",
    "audit_logs",
}


def test_all_15_models_registered_in_metadata() -> None:
    """Exactly the 15 approved entities are registered on Base.metadata."""
    assert len(REGISTERED_MODELS) == 15
    assert set(Base.metadata.tables.keys()) == EXPECTED_TABLES


def test_monetary_columns_use_numeric_never_float() -> None:
    """Monetary columns must use Numeric/Decimal, never floating-point types."""
    monetary_columns = [
        ("accounts", "balance"),
        ("accounts", "overdraft_limit"),
        ("transfers", "amount"),
        ("transactions", "amount"),
    ]
    for table_name, column_name in monetary_columns:
        col = Base.metadata.tables[table_name].c[column_name]
        assert isinstance(col.type, Numeric), f"{table_name}.{column_name} must be Numeric"
        assert col.type.precision == 18
        assert col.type.scale == 2


def test_required_check_and_unique_constraints_exist() -> None:
    """Verify key integrity constraints are declared in SQLAlchemy metadata."""
    approvals = Base.metadata.tables["approvals"]
    approval_checks = {
        c.name for c in approvals.constraints if isinstance(c, CheckConstraint)
    }
    assert "ck_approvals_exactly_one_target_request" in approval_checks

    transfers = Base.metadata.tables["transfers"]
    transfer_checks = {
        c.name for c in transfers.constraints if isinstance(c, CheckConstraint)
    }
    assert "ck_transfers_amount_positive" in transfer_checks
    assert "ck_transfers_confirmed_requires_timestamp" in transfer_checks
    assert "ck_transfers_executed_requires_timestamp" in transfer_checks
    assert transfers.c["idempotency_key"].unique is True

    accounts = Base.metadata.tables["accounts"]
    account_checks = {
        c.name for c in accounts.constraints if isinstance(c, CheckConstraint)
    }
    assert "ck_accounts_balance_respects_overdraft_rule" in account_checks
    assert accounts.c["account_number"].unique is True

    beneficiaries = Base.metadata.tables["beneficiaries"]
    beneficiary_uqs = {
        c.name for c in beneficiaries.constraints if isinstance(c, UniqueConstraint)
    }
    assert "uq_beneficiaries_customer_account_bank" in beneficiary_uqs

    cards = Base.metadata.tables["cards"]
    card_checks = {c.name for c in cards.constraints if isinstance(c, CheckConstraint)}
    assert "ck_cards_masked_number_format" in card_checks

    users = Base.metadata.tables["users"]
    assert users.c["email"].unique is True

    customers = Base.metadata.tables["customers"]
    assert customers.c["user_id"].unique is True
    assert customers.c["pdi"].unique is True

    refresh_tokens = Base.metadata.tables["refresh_tokens"]
    assert refresh_tokens.c["token_hash"].unique is True


def test_postgresql_ddl_compiles_for_all_tables() -> None:
    """Every table must compile cleanly to PostgreSQL DDL."""
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=dialect))
        assert f"CREATE TABLE {table.name}" in ddl


def test_settings_builds_postgresql_psycopg_url_from_components() -> None:
    """Settings assembles postgresql+psycopg URL from POSTGRES_* without hardcoding."""
    settings = Settings(
        _env_file=None,
        POSTGRES_HOST="localhost",
        POSTGRES_PORT=5432,
        POSTGRES_DB="ahlembank_test",
        POSTGRES_USER="tester",
        POSTGRES_PASSWORD="placeholder-not-real",
    )
    assert settings.DATABASE_URL == (
        "postgresql+psycopg://tester:placeholder-not-real@localhost:5432/ahlembank_test"
    )


def test_fastapi_health_endpoint() -> None:
    """GET /health returns 200 OK without touching the database."""
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"


def test_fastapi_db_health_endpoint_handles_missing_config(monkeypatch) -> None:
    """GET /health/db returns 503 cleanly when DATABASE_URL is not configured."""
    # Set (not delete): env vars take precedence over .env file values, and
    # empty strings are treated as unset by Settings._drop_empty_env_values —
    # this keeps the test hermetic even when .env configures a real database.
    for var in (
        "DATABASE_URL", "POSTGRES_HOST", "POSTGRES_DB",
        "POSTGRES_USER", "POSTGRES_PASSWORD",
    ):
        monkeypatch.setenv(var, "")

    from app.core import config, database

    config.get_settings.cache_clear()
    database.reset_engine()
    try:
        client = TestClient(create_app())
        response = client.get("/health/db")
        assert response.status_code == 503
        assert response.json()["database"] == "unavailable"
    finally:
        config.get_settings.cache_clear()
        database.reset_engine()
