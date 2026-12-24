"""Phase 4.6 unit tests — JWT handling, Argon2id passwords, rate limiting,
and authentication dependency behavior (no database required)."""

from __future__ import annotations

import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.security import HTTPAuthorizationCredentials

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import get_token_claims
from app.core.config import Settings
from app.core.exceptions import UnauthorizedError
from app.identity import authentication, jwt_handler
from app.identity.authentication import LoginRateLimiter
from app.identity.schemas import LoginRequest

SECRET = "unit-test-secret-key-with-at-least-32-bytes!!"


def _settings(**overrides) -> Settings:
    values = {
        "JWT_SECRET_KEY": SECRET,
        "JWT_ISSUER": "AhlemBank",
        "JWT_AUDIENCE": "AhlemBank-API",
        "ACCESS_TOKEN_TTL_SECONDS": 900,
    }
    values.update(overrides)
    return Settings(**values)


# ---------------------------------------------------------------------------
# jwt_handler
# ---------------------------------------------------------------------------


def test_access_token_roundtrip_contains_phase2_claims() -> None:
    user_id = uuid.uuid4()
    token, expires_in = jwt_handler.create_access_token(
        user_id=user_id, role="BANKING_CLIENT", pdi="PDI-ABC123", settings=_settings()
    )
    assert expires_in == 900
    claims = jwt_handler.decode_access_token(token, _settings())
    assert claims["sub"] == str(user_id)
    assert claims["role"] == "BANKING_CLIENT"
    assert claims["pdi"] == "PDI-ABC123"
    assert claims["iss"] == "AhlemBank"
    assert claims["aud"] == "AhlemBank-API"
    assert claims["type"] == "access"
    assert "balance" not in claims and "transactions" not in claims


def test_access_tokens_are_unique_via_jti() -> None:
    """Two tokens issued in the same second must still differ (refresh safety)."""
    kwargs = dict(user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi=None)
    first, _ = jwt_handler.create_access_token(settings=_settings(), **kwargs)
    second, _ = jwt_handler.create_access_token(settings=_settings(), **kwargs)
    assert first != second
    first_claims = jwt_handler.decode_access_token(first, _settings())
    second_claims = jwt_handler.decode_access_token(second, _settings())
    assert first_claims["jti"] != second_claims["jti"]


def test_access_token_without_pdi_still_valid() -> None:
    token, _ = jwt_handler.create_access_token(
        user_id=uuid.uuid4(), role="BANKING_ADMIN", pdi=None, settings=_settings()
    )
    claims = jwt_handler.decode_access_token(token, _settings())
    assert "pdi" not in claims
    assert claims["role"] == "BANKING_ADMIN"


def test_expired_token_rejected() -> None:
    settings = _settings(ACCESS_TOKEN_TTL_SECONDS=-10)
    token, _ = jwt_handler.create_access_token(
        user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi=None, settings=settings
    )
    with pytest.raises(UnauthorizedError):
        jwt_handler.decode_access_token(token, _settings())


def test_wrong_secret_rejected() -> None:
    token, _ = jwt_handler.create_access_token(
        user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi=None, settings=_settings()
    )
    other = _settings(JWT_SECRET_KEY="a-completely-different-secret-key-32b!")
    with pytest.raises(UnauthorizedError):
        jwt_handler.decode_access_token(token, other)


def test_wrong_issuer_and_audience_rejected() -> None:
    token, _ = jwt_handler.create_access_token(
        user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi=None, settings=_settings()
    )
    with pytest.raises(UnauthorizedError):
        jwt_handler.decode_access_token(token, _settings(JWT_ISSUER="EvilBank"))
    with pytest.raises(UnauthorizedError):
        jwt_handler.decode_access_token(token, _settings(JWT_AUDIENCE="EvilAPI"))


def test_missing_required_claims_and_wrong_type_rejected() -> None:
    settings = _settings()
    now = datetime.now(timezone.utc)
    base = {
        "sub": str(uuid.uuid4()),
        "role": "BANKING_CLIENT",
        "iss": "AhlemBank",
        "aud": "AhlemBank-API",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "type": "access",
        "jti": str(uuid.uuid4()),
    }
    for mutate in (
        lambda c: c.pop("sub"),
        lambda c: c.pop("role"),
        lambda c: c.update({"type": "refresh"}),
    ):
        claims = dict(base)
        mutate(claims)
        forged = jwt.encode(claims, SECRET, algorithm="HS256")
        with pytest.raises(UnauthorizedError):
            jwt_handler.decode_access_token(forged, settings)


def test_non_uuid_subject_rejected() -> None:
    now = datetime.now(timezone.utc)
    forged = jwt.encode(
        {
            "sub": "not-a-uuid",
            "role": "BANKING_CLIENT",
            "iss": "AhlemBank",
            "aud": "AhlemBank-API",
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "type": "access",
            "jti": str(uuid.uuid4()),
        },
        SECRET,
        algorithm="HS256",
    )
    with pytest.raises(UnauthorizedError):
        jwt_handler.decode_access_token(forged, _settings())


def test_missing_secret_fails_closed() -> None:
    settings = Settings(JWT_SECRET_KEY=None)
    with pytest.raises(Exception):
        jwt_handler.create_access_token(
            user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi=None, settings=settings
        )


# ---------------------------------------------------------------------------
# authentication — password hashing & refresh token helpers
# ---------------------------------------------------------------------------


def test_argon2id_password_hash_roundtrip() -> None:
    password_hash = authentication.hash_password("S3cur3!Passw0rd")
    assert password_hash.startswith("$argon2id$")
    assert authentication.verify_password(password_hash, "S3cur3!Passw0rd")
    assert not authentication.verify_password(password_hash, "wrong-password")


def test_verify_password_never_raises_on_bad_input() -> None:
    assert not authentication.verify_password("not-a-valid-hash", "anything")
    assert not authentication.verify_password("", "")


def test_refresh_token_is_opaque_and_hashed() -> None:
    token = authentication.generate_refresh_token()
    assert len(token) >= 32
    digest = authentication.hash_refresh_token(token)
    assert len(digest) == 64
    assert digest != token
    assert authentication.hash_refresh_token(token) == digest


# ---------------------------------------------------------------------------
# LoginRateLimiter
# ---------------------------------------------------------------------------


def test_rate_limiter_allows_then_blocks_and_resets() -> None:
    limiter = LoginRateLimiter()
    key = f"test|{uuid.uuid4()}"
    for _ in range(3):
        assert limiter.hit(key, max_attempts=3, window_seconds=60)
    assert not limiter.hit(key, max_attempts=3, window_seconds=60)
    limiter.reset(key)
    assert limiter.hit(key, max_attempts=3, window_seconds=60)
    limiter.clear()


def test_rate_limiter_window_expires() -> None:
    limiter = LoginRateLimiter()
    key = f"test|{uuid.uuid4()}"
    # Inject an expired attempt directly to avoid sleeping.
    limiter._attempts[key].append(time.monotonic() - 120)
    assert limiter.hit(key, max_attempts=1, window_seconds=60)
    limiter.clear()


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


def test_login_request_normalizes_email_but_preserves_password() -> None:
    req = LoginRequest(email="  Client@Example.COM ", password="  spaced pass  ")
    assert req.email == "client@example.com"
    assert req.password == "  spaced pass  "


# ---------------------------------------------------------------------------
# get_token_claims dependency (no DB required)
# ---------------------------------------------------------------------------


def _bearer(token: str | None) -> HTTPAuthorizationCredentials | None:
    if token is None:
        return None
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_get_token_claims_missing_credentials_unauthorized() -> None:
    with pytest.raises(UnauthorizedError):
        get_token_claims(_bearer(None), _settings())


def test_get_token_claims_valid_token_returns_claims() -> None:
    token, _ = jwt_handler.create_access_token(
        user_id=uuid.uuid4(), role="BANKING_CLIENT", pdi="PDI-1", settings=_settings()
    )
    claims = get_token_claims(_bearer(token), _settings())
    assert claims["role"] == "BANKING_CLIENT"


def test_get_token_claims_invalid_token_unauthorized() -> None:
    with pytest.raises(UnauthorizedError):
        get_token_claims(_bearer("garbage.token.value"), _settings())
