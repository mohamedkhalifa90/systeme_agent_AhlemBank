"""Phase 5.2 PostgreSQL integration tests — MCP JWT auth middleware.

Drives JWTAuthMiddleware end-to-end: real JWT verification + real user lookup
through resolve_current_user_context against a live database. Only the
session factory is swapped for a test-transaction session (same pattern as
the backend integration suite — outer transaction always rolls back).

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

MCP_SERVER_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = MCP_SERVER_DIR.parent / "backend"
for p in (str(MCP_SERVER_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.core.config import Settings
from app.identity.jwt_handler import create_access_token
from app.identity.models import Customer, Role, RoleName, User

from banking_mcp.auth import JWTAuthMiddleware
from banking_mcp.context import get_auth_context

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
JWT_TEST_SECRET = "mcp-integration-secret-key-with-32-bytes-min!!"

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL / DATABASE_URL not set; skipping live PostgreSQL tests.",
)


def _settings() -> Settings:
    return Settings(
        JWT_SECRET_KEY=JWT_TEST_SECRET,
        JWT_ISSUER="AhlemBank",
        JWT_AUDIENCE="AhlemBank-API",
        ACCESS_TOKEN_TTL_SECONDS=900,
    )


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(pg_engine):
    connection = pg_engine.connect()
    outer_tx = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer_tx.rollback()
    connection.close()


def _get_or_create_role(session: Session, name: RoleName) -> Role:
    role = session.scalar(select(Role).where(Role.name == name))
    if role is None:
        role = Role(name=name, description=name.value)
        session.add(role)
        session.flush()
    return role


def _seed_client(session: Session) -> tuple[User, Customer]:
    suffix = uuid.uuid4().hex[:8]
    role = _get_or_create_role(session, RoleName.BANKING_CLIENT)
    user = User(
        email=f"mcp-client-{suffix}@example.test",
        password_hash="x",
        role_id=role.id,
    )
    session.add(user)
    session.flush()
    customer = Customer(
        user_id=user.id,
        pdi=f"PDI-MCP-{suffix}",
        first_name="Mcp",
        last_name="Client",
    )
    session.add(customer)
    session.flush()
    return user, customer


def _token_for(user: User, customer: Customer) -> str:
    token, _ = create_access_token(
        user_id=user.id,
        role=user.role.name.value,
        pdi=customer.pdi,
        settings=_settings(),
    )
    return token


async def _ok_app(scope, receive, send):
    ctx = get_auth_context()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": json.dumps(
                {
                    "user_id": str(ctx.user_id),
                    "customer_id": str(ctx.customer_id),
                    "role": ctx.role,
                }
            ).encode(),
        }
    )


async def _noop_receive():
    return {"type": "http.request", "body": b"", "more_body": False}


class _Collector:
    def __init__(self):
        self.messages = []

    async def send(self, message):
        self.messages.append(message)

    @property
    def status(self):
        for msg in self.messages:
            if msg["type"] == "http.response.start":
                return msg["status"]
        return None

    @property
    def body(self):
        for msg in reversed(self.messages):
            if msg["type"] == "http.response.body":
                return json.loads(msg["body"].decode())
        return {}


def _drive(mw: JWTAuthMiddleware, token: str) -> _Collector:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    }

    async def main():
        out = _Collector()
        await mw(scope, _noop_receive, out.send)
        return out

    return asyncio.run(main())


@pytest.fixture()
def patched_session_scope(monkeypatch):
    """Redirect banking_mcp.auth.session_scope to a per-test session."""
    holder: dict[str, Session] = {}

    @contextmanager
    def scope_for_current():
        yield holder["session"]

    monkeypatch.setattr(
        "banking_mcp.auth.session_scope", scope_for_current
    )
    return holder


def test_valid_client_token_resolves_context(db_session, patched_session_scope):
    patched_session_scope["session"] = db_session
    user, customer = _seed_client(db_session)
    token = _token_for(user, customer)

    mw = JWTAuthMiddleware(_ok_app, settings=_settings())
    out = _drive(mw, token)

    assert out.status == 200
    assert out.body["user_id"] == str(user.id)
    assert out.body["customer_id"] == str(customer.id)
    assert out.body["role"] == "BANKING_CLIENT"
    with pytest.raises(PermissionError):
        get_auth_context()


def test_inactive_user_rejected(db_session, patched_session_scope):
    patched_session_scope["session"] = db_session
    user, customer = _seed_client(db_session)
    user.is_active = False
    db_session.flush()
    token = _token_for(user, customer)

    mw = JWTAuthMiddleware(_ok_app, settings=_settings())
    out = _drive(mw, token)
    assert out.status == 401


def test_unknown_user_rejected(db_session, patched_session_scope):
    patched_session_scope["session"] = db_session
    ghost = uuid.uuid4()
    token, _ = create_access_token(
        user_id=ghost, role="BANKING_CLIENT", pdi=None, settings=_settings()
    )
    mw = JWTAuthMiddleware(_ok_app, settings=_settings())
    out = _drive(mw, token)
    assert out.status == 401


def test_concurrent_requests_different_customers(db_session, patched_session_scope):
    patched_session_scope["session"] = db_session
    user_a, cust_a = _seed_client(db_session)
    user_b, cust_b = _seed_client(db_session)
    token_a = _token_for(user_a, cust_a)
    token_b = _token_for(user_b, cust_b)

    seen: dict[str, str] = {}

    async def app(scope, receive, send):
        ctx = get_auth_context()
        await asyncio.sleep(0.01)
        seen[str(ctx.user_id)] = str(ctx.customer_id)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    mw = JWTAuthMiddleware(app, settings=_settings())

    async def drive(token):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }
        out = _Collector()
        await mw(scope, _noop_receive, out.send)
        return out.status

    async def main():
        return await asyncio.gather(drive(token_a), drive(token_b))

    statuses = asyncio.run(main())
    assert statuses == [200, 200]
    assert seen == {str(user_a.id): str(cust_a.id), str(user_b.id): str(cust_b.id)}
