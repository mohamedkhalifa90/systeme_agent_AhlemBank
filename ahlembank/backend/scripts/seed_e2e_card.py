"""Seed ONE fictitious payment card for the existing E2E test customer.

Attaches a simulated DEBIT card to the E2E CHECKING account so the card
block/unblock approval workflow can be tested end-to-end.

Creates (idempotently, get-or-create):
  Customer (existing, by PDI) → Account TN-E2E-CHK-001 (existing)
    → Card (masked number only — NEVER a real card number)

Card data (fixed):
  masked_number    : "**** **** **** 4242"   (DB CHECK: 4 masked groups + 4 digits)
  card_type        : DEBIT
  expiration_month : 12
  expiration_year  : 2030
  status           : ACTIVE

|--------------------------------------------------------------------------
SAFETY GUARDS — the script refuses to run unless ALL hold:
  1. SEED_E2E_CONFIRM=YES            (explicit opt-in env var)
  2. DATABASE_URL host is local      (localhost / 127.0.0.1 / ::1)
     …or SEED_E2E_ALLOW_REMOTE=YES is also set (escape hatch, logged loudly)

USAGE (manual, from the backend directory):

    cd ahlembank/backend
    $env:SEED_E2E_CONFIRM="YES"
    $env:E2E_CUSTOMER_PDI="PDI-E2E-0001"        # optional, this is the default
    .venv\\Scripts\\python.exe scripts\\seed_e2e_card.py

The database comes from Settings: DATABASE_URL, or assembled from
POSTGRES_HOST/PORT/DB/USER/PASSWORD (root .env is loaded automatically).

ENVIRONMENT VARIABLES
  SEED_E2E_CONFIRM        required = "YES"
  E2E_CUSTOMER_PDI        optional, default "PDI-E2E-0001"
                          (must match the customer created by
                          scripts/seed_e2e_customer.py)
  SEED_E2E_ALLOW_REMOTE   optional = "YES" to permit non-local DB hosts

The script prints IDs only — never secrets. Re-running is safe: an
existing identical card is reused, never duplicated.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NoReturn

# Make ``app`` importable when run as ``python scripts/seed_e2e_card.py``.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select
from sqlalchemy.orm import Session

import app.core.model_registry  # noqa: F401 — register all ORM models

from app.banking.accounts.models import Account
from app.banking.cards.models import Card, CardStatus, CardType
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.identity.models import Customer

CHECKING_NUMBER = "TN-E2E-CHK-001"
MASKED_NUMBER = "**** **** **** 4242"
CARD_TYPE = CardType.DEBIT
EXPIRATION_MONTH = 12
EXPIRATION_YEAR = 2030
CARD_STATUS = CardStatus.ACTIVE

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


def _get_e2e_customer(session: Session, pdi: str) -> Customer:
    customer = session.scalar(select(Customer).where(Customer.pdi == pdi))
    if customer is None:
        _fail(
            f"E2E customer with pdi='{pdi}' not found. Run "
            "scripts/seed_e2e_customer.py first."
        )
    return customer


def _get_checking_account(session: Session, customer: Customer) -> Account:
    account = session.scalar(
        select(Account).where(
            Account.account_number == CHECKING_NUMBER,
            Account.customer_id == customer.id,  # ownership enforced
        )
    )
    if account is None:
        _fail(
            f"Account '{CHECKING_NUMBER}' not found for customer "
            f"pdi='{customer.pdi}'. Run scripts/seed_e2e_customer.py first."
        )
    return account


def _get_or_create_card(session: Session, account: Account) -> tuple[Card, bool]:
    card = session.scalar(
        select(Card).where(
            Card.account_id == account.id,
            Card.masked_number == MASKED_NUMBER,
        )
    )
    if card is not None:
        print(f"Card exists, reusing: masked={MASKED_NUMBER} "
              f"(id={card.id}, status={card.status.value})")
        return card, False
    card = Card(
        account_id=account.id,
        masked_number=MASKED_NUMBER,
        card_type=CARD_TYPE,
        expiration_month=EXPIRATION_MONTH,
        expiration_year=EXPIRATION_YEAR,
        status=CARD_STATUS,
    )
    session.add(card)
    session.flush()
    print(f"Created card: masked={MASKED_NUMBER} type={CARD_TYPE.value} "
          f"exp={EXPIRATION_MONTH:02d}/{EXPIRATION_YEAR} "
          f"status={CARD_STATUS.value} (id={card.id})")
    return card, True


def main() -> None:
    _enforce_safety_guards()

    pdi = os.getenv("E2E_CUSTOMER_PDI", "PDI-E2E-0001").strip()

    session_factory = get_session_factory()
    session: Session = session_factory()
    try:
        with session.begin():
            customer = _get_e2e_customer(session, pdi)
            account = _get_checking_account(session, customer)
            card, created = _get_or_create_card(session, account)
    except SystemExit:
        session.rollback()
        raise
    except Exception as exc:
        session.rollback()
        _fail(f"Seed failed, transaction rolled back: {exc}")
    finally:
        session.close()

    print("\n=== E2E card ready ===")
    print(f"  customer : pdi={customer.pdi} (id={customer.id})")
    print(f"  account  : {account.account_number} (id={account.id})")
    print(f"  card_id  : {card.id} "
          f"({'created' if created else 'existing'})")
    print("Test block: POST /api/v1/cards/{card_id}/requests "
          '{"request_type": "BLOCK", "reason": "..."}')


if __name__ == "__main__":
    main()
