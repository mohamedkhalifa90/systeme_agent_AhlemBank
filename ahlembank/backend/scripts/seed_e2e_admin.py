"""Seed ONE synthetic BANKING_ADMIN user for local E2E approval tests.

Creates (idempotently, get-or-create):
  Role(BANKING_ADMIN) → User (active, NO Customer profile)

The admin user can log in via POST /api/v1/auth/login and call the
/api/v1/approvals endpoints (card block/unblock and dispute decisions).

|--------------------------------------------------------------------------
SAFETY GUARDS — the script refuses to run unless ALL hold:
  1. SEED_E2E_CONFIRM=YES            (explicit opt-in env var)
  2. DATABASE_URL host is local      (localhost / 127.0.0.1 / ::1)
     …or SEED_E2E_ALLOW_REMOTE=YES is also set (escape hatch, logged loudly)

USAGE (manual, from the backend directory):

    cd ahlembank/backend
    $env:SEED_E2E_CONFIRM="YES"
    $env:E2E_ADMIN_PASSWORD="<choose-a-test-password>"   # min 8 chars
    .venv\\Scripts\\python.exe scripts\\seed_e2e_admin.py

    # optional overrides:
    #   $env:E2E_ADMIN_EMAIL="e2e.admin@ahlembank.test"   # default below

The database comes from Settings: DATABASE_URL, or assembled from
POSTGRES_HOST/PORT/DB/USER/PASSWORD (root .env is loaded automatically).

ENVIRONMENT VARIABLES
  SEED_E2E_CONFIRM        required = "YES"
  E2E_ADMIN_EMAIL         optional, default "e2e.admin@ahlembank.test"
  E2E_ADMIN_PASSWORD      required — plaintext ONLY in env; stored as
                          Argon2id hash via hash_password(). Never printed.
  SEED_E2E_ALLOW_REMOTE   optional = "YES" to permit non-local DB hosts

The script prints IDs and the email only — never the password or any
secret. Re-running is safe: an existing matching user is reused.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NoReturn

# Make ``app`` importable when run as ``python scripts/seed_e2e_admin.py``.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.model_registry  # noqa: F401 — register all ORM models

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.identity.authentication import hash_password
from app.identity.models import Role, RoleName, User

DEFAULT_ADMIN_EMAIL = "e2e.admin@ahlembank.test"

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _fail(message: str) -> NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(2)


def _enforce_safety_guards() -> None:
    """Refuse to run unless explicitly confirmed against a local test DB."""
    if os.getenv("SEED_E2E_CONFIRM") != "YES":
        _fail(
            "Refusing to run: set SEED_E2E_CONFIRM=YES to confirm this is "
            "a disposable local test database."
        )

    settings = get_settings()
    database_url = settings.DATABASE_URL
    if not database_url:
        _fail(
            "DATABASE_URL is not configured. Set DATABASE_URL or the "
            "POSTGRES_* variables (see .env.example)."
        )

    from sqlalchemy.engine import make_url

    host = (make_url(database_url).host or "").lower()
    remote_ok = os.getenv("SEED_E2E_ALLOW_REMOTE") == "YES"
    if host not in _LOCAL_HOSTS and not remote_ok:
        _fail(
            f"Refusing to run against non-local database host '{host}'. "
            "This script is for local test databases only. If you are "
            "certain, set SEED_E2E_ALLOW_REMOTE=YES."
        )
    if remote_ok and host not in _LOCAL_HOSTS:
        print(f"WARNING: SEED_E2E_ALLOW_REMOTE=YES — targeting host '{host}'.")


def _get_or_create_admin_role(session: Session) -> Role:
    role = session.scalar(
        select(Role).where(Role.name == RoleName.BANKING_ADMIN)
    )
    if role is None:
        role = Role(
            name=RoleName.BANKING_ADMIN,
            description="Banking administrator (E2E seed)",
        )
        session.add(role)
        session.flush()
        print("Created role BANKING_ADMIN")
    return role


def _get_or_create_admin_user(
    session: Session, role: Role, email: str, password: str
) -> tuple[User, bool]:
    user = session.scalar(select(User).where(User.email == email))
    if user is not None:
        # Fail loudly on mismatch — never silently reuse a wrong/inactive
        # account or a non-admin role for an "admin" seed.
        if user.role_id != role.id or not user.is_active:
            _fail(
                f"User '{email}' already exists but is not an active "
                "BANKING_ADMIN (role or is_active mismatch). Resolve "
                "manually — refusing to alter it."
            )
        print(f"Admin user exists, reusing: {email} (id={user.id})")
        return user, False
    user = User(
        email=email,
        password_hash=hash_password(password),  # Argon2id — never plaintext
        role_id=role.id,
        is_active=True,
    )
    session.add(user)
    session.flush()
    print(f"Created admin user: {email} (id={user.id})")
    return user, True


def main() -> None:
    _enforce_safety_guards()

    email = os.getenv("E2E_ADMIN_EMAIL", DEFAULT_ADMIN_EMAIL).strip()
    if not email:
        _fail("E2E_ADMIN_EMAIL must not be empty.")
    password = os.getenv("E2E_ADMIN_PASSWORD", "")
    if len(password) < 8:
        _fail(
            "E2E_ADMIN_PASSWORD is required (min 8 chars). It is hashed "
            "with Argon2id before storage and never printed."
        )

    session_factory = get_session_factory()
    session: Session = session_factory()
    try:
        with session.begin():
            role = _get_or_create_admin_role(session)
            user, created = _get_or_create_admin_user(
                session, role, email, password
            )
    except SystemExit:
        session.rollback()
        raise
    except Exception as exc:
        session.rollback()
        _fail(f"Seed failed, transaction rolled back: {exc}")
    finally:
        session.close()

    print("\n=== E2E admin ready ===")
    print(f"  email : {email}")
    print(f"  user_id: {user.id}")
    print(f"  role  : BANKING_ADMIN (active={user.is_active})")
    print(f"  status: {'created' if created else 'existing'}")
    print("Login: POST /api/v1/auth/login {email, password}")
    print("Then use the returned access_token for /api/v1/approvals/*")


if __name__ == "__main__":
    main()
