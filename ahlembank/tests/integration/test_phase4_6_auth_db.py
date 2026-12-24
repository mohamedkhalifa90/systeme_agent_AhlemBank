"""Phase 4.6 PostgreSQL integration tests — JWT auth, refresh rotation,
logout revocation, rate limiting, and role separation.

Uses join_transaction_mode="create_savepoint" so service commits release
savepoints and the outer transaction always rolls back cleanly.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import get_db
from app.banking.accounts.models import Account, AccountStatus, AccountType
from app.banking.audit.models import AuditLog
from app.core.config import get_settings
from app.identity.authentication import hash_password, login_rate_limiter
from app.identity.models import Customer, RefreshToken, Role, RoleName, User
from app.main import create_app

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
JWT_TEST_SECRET = "integration-test-secret-key-with-32-bytes-min!!"

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL / DATABASE_URL not set; skipping live PostgreSQL tests.",
)

CLIENT_PASSWORD = "ClientPassw0rd!"
ADMIN_PASSWORD = "AdminPassw0rd!"


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(pg_engine):
    connection = pg_engine.connect()
    outer_tx = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        if outer_tx.is_active:
            outer_tx.rollback()
        connection.close()


@pytest.fixture()
def auth_env(monkeypatch):
    """Configure a JWT secret for the real authentication path."""
    monkeypatch.setenv("JWT_SECRET_KEY", JWT_TEST_SECRET)
    get_settings.cache_clear()
    login_rate_limiter.clear()
    yield
    get_settings.cache_clear()
    login_rate_limiter.clear()


def _get_or_create_role(session: Session, name: RoleName, description: str):
    role = session.scalar(select(Role).where(Role.name == name))
    if role is None:
        role = Role(name=name, description=description)
        session.add(role)
        session.flush()
    return role


def _seed_auth_users(session: Session):
    """Seed client+admin users with real Argon2id password hashes."""
    suffix = uuid.uuid4().hex[:8]
    client_role = _get_or_create_role(session, RoleName.BANKING_CLIENT, "Retail client")
    admin_role = _get_or_create_role(session, RoleName.BANKING_ADMIN, "Banking admin")

    client_user = User(
        email=f"p46-client-{suffix}@example.test",
        password_hash=hash_password(CLIENT_PASSWORD),
        role_id=client_role.id,
    )
    admin_user = User(
        email=f"p46-admin-{suffix}@example.test",
        password_hash=hash_password(ADMIN_PASSWORD),
        role_id=admin_role.id,
    )
    inactive_user = User(
        email=f"p46-inactive-{suffix}@example.test",
        password_hash=hash_password(CLIENT_PASSWORD),
        role_id=client_role.id,
        is_active=False,
    )
    session.add_all([client_user, admin_user, inactive_user])
    session.flush()

    customer = Customer(
        user_id=client_user.id,
        pdi=f"PDI-46-{suffix}",
        first_name="Auth",
        last_name="Customer",
    )
    session.add(customer)
    session.flush()

    account = Account(
        customer_id=customer.id,
        account_number=f"TN4646{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("500.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add(account)
    session.commit()
    return {
        "client_user": client_user,
        "admin_user": admin_user,
        "inactive_user": inactive_user,
        "customer": customer,
        "account": account,
        "suffix": suffix,
    }


def _real_auth_client(db_session: Session) -> TestClient:
    """Client that exercises the REAL get_current_user JWT path."""
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _login(client: TestClient, email: str, password: str):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _audit_count(session: Session, action: str) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == action)
        )
        or 0
    )


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


def test_login_success_issues_tokens_and_grants_access_pg(
    db_session: Session, auth_env
) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    resp = _login(client, data["client_user"].email, CLIENT_PASSWORD)
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert body["refresh_token"]

    claims = jwt.decode(
        body["access_token"],
        JWT_TEST_SECRET,
        algorithms=["HS256"],
        audience="AhlemBank-API",
        issuer="AhlemBank",
    )
    assert claims["sub"] == str(data["client_user"].id)
    assert claims["role"] == "BANKING_CLIENT"
    assert claims["pdi"] == data["customer"].pdi
    assert claims["type"] == "access"

    # Access token authorizes a customer endpoint through real JWT auth.
    accounts = client.get("/api/v1/accounts", headers=_bearer(body["access_token"]))
    assert accounts.status_code == 200
    assert accounts.json()["total"] == 1

    # Refresh token is stored only as a SHA-256 hash.
    stored = db_session.scalar(
        select(RefreshToken).where(RefreshToken.user_id == data["client_user"].id)
    )
    assert stored is not None
    assert stored.token_hash != body["refresh_token"]
    assert len(stored.token_hash) == 64
    assert stored.expires_at > datetime.now(timezone.utc)
    assert stored.revoked_at is None

    assert _audit_count(db_session, "AUTH_LOGIN_SUCCESS") == 1


def test_login_failures_are_generic_and_audited_pg(
    db_session: Session, auth_env
) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    wrong = _login(client, data["client_user"].email, "WrongPassword!")
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "UNAUTHORIZED"

    unknown = _login(client, f"ghost-{data['suffix']}@example.test", "whatever123")
    assert unknown.status_code == 401
    assert unknown.json()["error"]["code"] == "UNAUTHORIZED"

    assert _audit_count(db_session, "AUTH_LOGIN_FAILURE") == 2


def test_login_inactive_user_forbidden_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    resp = _login(client, data["inactive_user"].email, CLIENT_PASSWORD)
    assert resp.status_code == 403


def test_login_rate_limit_returns_429_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    codes = [
        _login(client, data["client_user"].email, "bad-pass").status_code
        for _ in range(6)
    ]
    assert codes[:5] == [401] * 5
    assert codes[5] == 429


# ---------------------------------------------------------------------------
# Refresh rotation & reuse detection
# ---------------------------------------------------------------------------


def test_refresh_rotates_tokens_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    login = _login(client, data["client_user"].email, CLIENT_PASSWORD).json()
    first_refresh = login["refresh_token"]

    rotated = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first_refresh}
    )
    assert rotated.status_code == 200
    rotated_body = rotated.json()
    assert rotated_body["refresh_token"] != first_refresh
    assert rotated_body["access_token"] != login["access_token"]

    # Old token is revoked in the database.
    old_hash = hashlib.sha256(first_refresh.encode()).hexdigest()
    old_row = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == old_hash)
    )
    assert old_row is not None and old_row.revoked_at is not None

    # New pair works.
    again = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": rotated_body["refresh_token"]}
    )
    assert again.status_code == 200

    assert _audit_count(db_session, "TOKEN_REFRESHED") == 2


def test_refresh_token_reuse_revokes_all_tokens_pg(
    db_session: Session, auth_env
) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    login = _login(client, data["client_user"].email, CLIENT_PASSWORD).json()
    first_refresh = login["refresh_token"]

    rotated = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first_refresh}
    ).json()

    # Reusing the already-rotated token must be rejected AND nuke the session.
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": first_refresh})
    assert reuse.status_code == 401

    newest = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": rotated["refresh_token"]}
    )
    assert newest.status_code == 401

    active = db_session.scalar(
        select(func.count())
        .select_from(RefreshToken)
        .where(
            RefreshToken.user_id == data["client_user"].id,
            RefreshToken.revoked_at.is_(None),
        )
    )
    assert active == 0
    # Two DISTINCT revoked tokens were replayed in this scenario: the rotated
    # token A (rejected once) and the containment-revoked token B (rejected
    # once). Each replay is a separate security event and is audited as such.
    assert _audit_count(db_session, "REFRESH_TOKEN_REUSE_DETECTED") == 2


def test_invalid_refresh_token_rejected_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    resp = client.post("/api/v1/auth/refresh", json={"refresh_token": "bogus-token"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


def test_logout_revokes_refresh_token_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    login = _login(client, data["client_user"].email, CLIENT_PASSWORD).json()
    logout = client.post(
        "/api/v1/auth/logout", json={"refresh_token": login["refresh_token"]}
    )
    assert logout.status_code == 204

    refresh = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]}
    )
    assert refresh.status_code == 401

    # Idempotent: second logout still succeeds.
    assert (
        client.post(
            "/api/v1/auth/logout", json={"refresh_token": login["refresh_token"]}
        ).status_code
        == 204
    )
    assert _audit_count(db_session, "TOKEN_REVOKED") == 1


# ---------------------------------------------------------------------------
# Access-token enforcement through real get_current_user
# ---------------------------------------------------------------------------


def test_expired_and_tampered_access_tokens_rejected_pg(
    db_session: Session, auth_env
) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": str(data["client_user"].id),
            "role": "BANKING_CLIENT",
            "iss": "AhlemBank",
            "aud": "AhlemBank-API",
            "iat": now - timedelta(hours=1),
            "exp": now - timedelta(minutes=1),
            "type": "access",
            "jti": str(uuid.uuid4()),
        },
        JWT_TEST_SECRET,
        algorithm="HS256",
    )
    assert (
        client.get("/api/v1/accounts", headers=_bearer(expired)).status_code == 401
    )

    login = _login(client, data["client_user"].email, CLIENT_PASSWORD).json()
    tampered = login["access_token"][:-4] + "AAAA"
    assert (
        client.get("/api/v1/accounts", headers=_bearer(tampered)).status_code == 401
    )

    assert (
        client.get("/api/v1/accounts").status_code == 401
    )


def test_deactivated_user_token_rejected_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    login = _login(client, data["client_user"].email, CLIENT_PASSWORD).json()
    db_session.refresh(data["client_user"])
    data["client_user"].is_active = False
    db_session.commit()

    resp = client.get("/api/v1/accounts", headers=_bearer(login["access_token"]))
    assert resp.status_code == 401


def test_role_separation_with_real_jwt_pg(db_session: Session, auth_env) -> None:
    data = _seed_auth_users(db_session)
    client = _real_auth_client(db_session)

    client_token = _login(
        client, data["client_user"].email, CLIENT_PASSWORD
    ).json()["access_token"]
    admin_token = _login(
        client, data["admin_user"].email, ADMIN_PASSWORD
    ).json()["access_token"]

    # BANKING_CLIENT: customer endpoints OK, admin approvals denied.
    assert client.get("/api/v1/accounts", headers=_bearer(client_token)).status_code == 200
    assert client.get("/api/v1/approvals", headers=_bearer(client_token)).status_code == 403

    # BANKING_ADMIN: approvals OK, customer endpoints denied (no customer_id).
    assert client.get("/api/v1/approvals", headers=_bearer(admin_token)).status_code == 200
    assert client.get("/api/v1/accounts", headers=_bearer(admin_token)).status_code == 403
