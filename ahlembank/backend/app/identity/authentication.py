"""Credential handling: Argon2id password hashing, opaque refresh tokens,
and a basic in-memory login rate limiter (Phase 4.6).

Framework-agnostic: no FastAPI or HTTP dependencies.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import (
    Argon2Error,
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)

# Argon2id is the PasswordHasher default type; parameters follow OWASP guidance.
_PASSWORD_HASHER = PasswordHasher()

# 256-bit opaque refresh tokens; only their SHA-256 digest is persisted.
REFRESH_TOKEN_BYTES = 48


def hash_password(password: str) -> str:
    """Return an Argon2id hash of the plaintext password."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Return True when ``password`` matches the stored Argon2id hash.

    Never raises for malformed hashes or mismatched passwords.
    """
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError, Argon2Error):
        return False


def generate_refresh_token() -> str:
    """Generate a cryptographically secure opaque refresh token."""
    return secrets.token_urlsafe(REFRESH_TOKEN_BYTES)


def hash_refresh_token(token: str) -> str:
    """Return the SHA-256 hex digest stored in ``refresh_tokens.token_hash``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class LoginRateLimiter:
    """In-memory sliding-window limiter for login attempts.

    Process-local only (no Redis yet); sufficient for basic brute-force
    protection on a single-instance deployment.
    """

    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, *, max_attempts: int, window_seconds: int) -> bool:
        """Record an attempt and return True while under the limit."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            attempts = self._attempts[key]
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if len(attempts) >= max_attempts:
                return False
            attempts.append(now)
            return True

    def reset(self, key: str) -> None:
        """Clear recorded attempts (e.g. after a successful login)."""
        with self._lock:
            self._attempts.pop(key, None)

    def clear(self) -> None:
        """Remove all recorded attempts (test isolation)."""
        with self._lock:
            self._attempts.clear()


login_rate_limiter = LoginRateLimiter()
