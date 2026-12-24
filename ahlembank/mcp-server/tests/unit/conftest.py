"""Shared helpers for MCP server tests (no database required)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest

SECRET = "mcp-unit-test-secret-key-with-32-bytes-min!!"


def make_settings(secret: str = SECRET):
    from app.core.config import Settings

    return Settings(
        JWT_SECRET_KEY=secret,
        JWT_ISSUER="AhlemBank",
        JWT_AUDIENCE="AhlemBank-API",
        ACCESS_TOKEN_TTL_SECONDS=900,
    )


def sign_token(
    *,
    secret: str = SECRET,
    sub: str | None = None,
    role: str = "BANKING_CLIENT",
    audience: str = "AhlemBank-API",
    issuer: str = "AhlemBank",
    expires_in: int = 900,
    extra_claims: dict | None = None,
) -> str:
    """Craft a JWT directly (valid or invalid variants for tests)."""
    now = datetime.now(timezone.utc)
    claims = {
        "sub": sub or str(uuid.uuid4()),
        "role": role,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
        "type": "access",
        "jti": str(uuid.uuid4()),
    }
    if extra_claims:
        claims.update(extra_claims)
    return jwt.encode(claims, secret, algorithm="HS256")


class ASGIProbe:
    """Minimal ASGI harness: captures response and runs a stub downstream app."""

    def __init__(self, downstream):
        self.downstream = downstream
        self.scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": [],
            "query_string": b"",
        }
        self.sent: list[dict] = []

    def with_token(self, token: str | None) -> "ASGIProbe":
        if token is not None:
            self.scope["headers"] = [
                (b"authorization", f"Bearer {token}".encode())
            ]
        return self

    async def receive(self):
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(self, message):
        self.sent.append(message)

    @property
    def status(self) -> int | None:
        for msg in self.sent:
            if msg["type"] == "http.response.start":
                return msg["status"]
        return None

    @property
    def body(self) -> dict:
        for msg in reversed(self.sent):
            if msg["type"] == "http.response.body":
                return json.loads(msg["body"].decode())
        return {}
