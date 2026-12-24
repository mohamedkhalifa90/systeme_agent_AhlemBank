"""Unit tests for JWT auth middleware — no database required.

Valid-token resolution is exercised with a monkeypatched user resolver so
these tests cover token rejection, context lifecycle, and isolation without
PostgreSQL. Real end-to-end DB-backed flows live in tests/integration.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
import pytest

from app.api.dependencies import CurrentUserContext
from banking_mcp.auth import JWTAuthMiddleware
from banking_mcp.context import (
    AuthContext,
    get_auth_context,
    set_auth_context,
    reset_auth_context,
)

from conftest import make_settings, sign_token


def _fake_user_ctx(sub: str) -> CurrentUserContext:
    uid = uuid.UUID(sub)
    return CurrentUserContext(
        user_id=uid, role="BANKING_CLIENT", pdi=None, customer_id=uid
    )


def _patch_resolver(monkeypatch, resolver):
    """Replace DB-backed resolution with an in-memory resolver."""
    monkeypatch.setattr(
        "banking_mcp.auth.resolve_current_user_context", resolver
    )
    monkeypatch.setattr(
        "banking_mcp.auth.session_scope",
        lambda: _null_session_scope(),
    )


@contextmanager
def _null_session_scope():
    yield object()  # session is opaque to the patched resolver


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
                {"user_id": str(ctx.user_id), "role": ctx.role}
            ).encode(),
        }
    )


def _scope(token: str | None = None, header: bytes | None = None) -> dict:
    headers = []
    if header is not None:
        headers.append((b"authorization", header))
    elif token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return {"type": "http", "method": "POST", "path": "/mcp", "headers": headers}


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


def _drive(middleware, scope, app=None):
    """Run one request through the middleware; returns collected messages."""

    async def main():
        out = _Collector()
        await middleware(scope, _noop_receive, out.send)
        return out

    return asyncio.run(main())


def test_missing_authorization_header_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    out = _drive(mw, _scope())
    assert out.status == 401
    assert out.body["error"]["code"] == "UNAUTHORIZED"


def test_malformed_token_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    out = _drive(mw, _scope(header=b"Bearer not-a-jwt"))
    assert out.status == 401


def test_expired_token_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    out = _drive(mw, _scope(token=sign_token(expires_in=-60)))
    assert out.status == 401


def test_tampered_token_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    token = sign_token()
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    out = _drive(mw, _scope(token=tampered))
    assert out.status == 401


def test_wrong_audience_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    out = _drive(mw, _scope(token=sign_token(audience="SomeOtherAPI")))
    assert out.status == 401


def test_wrong_secret_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    token = sign_token(secret="attacker-secret-key-32-bytes-padded!!!")
    out = _drive(mw, _scope(token=token))
    assert out.status == 401


def test_missing_required_claim_rejected():
    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid.uuid4()),
        "role": "BANKING_CLIENT",
        "iss": "AhlemBank",
        "aud": "AhlemBank-API",
        "iat": now,
        "exp": now + timedelta(seconds=900),
        "type": "access",
        # no jti — must be rejected by required-claims validation
    }
    token = pyjwt.encode(
        claims, "mcp-unit-test-secret-key-with-32-bytes-min!!", algorithm="HS256"
    )
    out = _drive(mw, _scope(token=token))
    assert out.status == 401


def test_valid_token_sets_and_resets_context(monkeypatch):
    sub = str(uuid.uuid4())
    _patch_resolver(monkeypatch, lambda claims, db: _fake_user_ctx(claims["sub"]))

    mw = JWTAuthMiddleware(_ok_app, settings=make_settings())
    out = _drive(mw, _scope(token=sign_token(sub=sub)))

    assert out.status == 200
    assert out.body["user_id"] == sub
    # ContextVar must be reset after the request completes
    with pytest.raises(PermissionError):
        get_auth_context()


def test_context_reset_on_downstream_exception(monkeypatch):
    sub = str(uuid.uuid4())
    _patch_resolver(monkeypatch, lambda claims, db: _fake_user_ctx(claims["sub"]))

    async def failing_app(scope, receive, send):
        raise RuntimeError("downstream boom")

    mw = JWTAuthMiddleware(failing_app, settings=make_settings())

    async def main():
        with pytest.raises(RuntimeError):
            await mw(_scope(token=sign_token(sub=sub)), _noop_receive, _Collector().send)
        with pytest.raises(PermissionError):
            get_auth_context()

    asyncio.run(main())


def test_concurrent_requests_isolated(monkeypatch):
    """Two simultaneous requests with different identities stay isolated."""
    seen: dict[str, str] = {}

    def resolver(claims, db):
        return _fake_user_ctx(claims["sub"])

    _patch_resolver(monkeypatch, resolver)

    async def app(scope, receive, send):
        ctx = get_auth_context()
        await asyncio.sleep(0.01)  # overlap the two contexts in time
        seen[str(ctx.user_id)] = ctx.role
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    mw = JWTAuthMiddleware(app, settings=make_settings())
    sub_a, sub_b = str(uuid.uuid4()), str(uuid.uuid4())

    async def drive(sub):
        out = _Collector()
        await mw(_scope(token=sign_token(sub=sub)), _noop_receive, out.send)
        return out.status

    async def main():
        return await asyncio.gather(drive(sub_a), drive(sub_b))

    statuses = asyncio.run(main())
    assert statuses == [200, 200]
    assert set(seen) == {sub_a, sub_b}
    with pytest.raises(PermissionError):
        get_auth_context()


def test_non_http_scope_passes_through():
    called = []

    async def lifespan_app(scope, receive, send):
        called.append(scope["type"])

    mw = JWTAuthMiddleware(lifespan_app, settings=make_settings())
    asyncio.run(mw({"type": "lifespan"}, _noop_receive, _Collector().send))
    assert called == ["lifespan"]


def test_contextvar_set_reset_cycle():
    ctx = AuthContext(user_id=uuid.uuid4(), role="BANKING_CLIENT")
    token = set_auth_context(ctx)
    assert get_auth_context() is ctx
    reset_auth_context(token)
    with pytest.raises(PermissionError):
        get_auth_context()
