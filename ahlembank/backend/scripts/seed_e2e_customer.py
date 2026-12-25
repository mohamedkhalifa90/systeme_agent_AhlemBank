"""Seed ONE synthetic E2E test customer for agent integration tests.

Creates (idempotently, get-or-create):
  Role(BANKING_CLIENT) → User → Customer → 2 Accounts → Transactions.

Accounts (all TND, ACTIVE):
  CHECKING  TN-E2E-CHK-001  balance 5,000.00
  SAVINGS   TN-E2E-SAV-001  balance 12,000.00

Transaction history is constructed so that, per account,
    opening credits - debits == configured balance
(with an explicit opening deposit making the math exact — verified below).

--------------------------------------------------------------------------
SAFETY GUARDS — the script refuses to run unless ALL hold:
  1. SEED_E2E_CONFIRM=YES            (explicit opt-in env var)
  2. DATABASE_URL host is local      (localhost / 127.0.0.1 / ::1)
     …or SEED_E2E_ALLOW_REMOTE=YES is also set (escape hatch, logged loudly)

USAGE (manual, from the repo root or backend/):

    cd ahlembank/backend
    set SEED_E2E_CONFIRM=YES
    set E2E_CUSTOMER_EMAIL=e2e.customer@ahlembank.test
    set E2E_CUSTOMER_PASSWORD=<choose-a-test-password>
    python scripts/seed_e2e_customer.py

    # PowerShell:
    $env:SEED_E2E_CONFIRM="YES"; $env:E2E_CUSTOMER_EMAIL="..."; `
      $env:E2E_CUSTOMER_PASSWORD="..."; python scripts/seed_e2e_customer.py

The database comes from Settings: DATABASE_URL, or assembled from
POSTGRES_HOST/PORT/DB/USER/PASSWORD (root .env is loaded automatically).

ENVIRONMENT VARIABLES
  SEED_E2E_CONFIRM        required = "YES"
  E2E_CUSTOMER_EMAIL      required — login email for the test customer
  E2E_CUSTOMER_PASSWORD   required — plaintext ONLY in env; stored as
                          Argon2id hash via hash_password(). Never printed.
  E2E_CUSTOMER_PDI        optional, default "PDI-E2E-0001" (unique)
  E2E_CUSTOMER_FIRST_NAME optional, default "E2E"
  E2E_CUSTOMER_LAST_NAME  optional, default "Customer"
  SEED_E2E_ALLOW_REMOTE   optional = "YES" to permit non-local DB hosts

The script prints IDs, emails-safe identifiers and balances — never the
password or any secret. Re-running is safe: existing rows are reused.
"""

from __future__ import annotations
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import NoReturn

# Make ``app`` importable when run as ``python scripts/seed_e2e_customer.py``.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import select
from sqlalchemy.orm import Session
import app.core.model_registry

from app.banking.accounts.models import Account, AccountStatus, AccountType
from app.banking.transactions.models import (
    Transaction,
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.identity.authentication import hash_password
from app.identity.models import Customer, Role, RoleName, User

# --------------------------------------------------------------------------
# Deterministic seed plan — balances and transactions are mathematically
# consistent BY CONSTRUCTION and re-verified before commit.
# --------------------------------------------------------------------------

CHECKING_NUMBER = "TN-E2E-CHK-001"
SAVINGS_NUMBER = "TN-E2E-SAV-001"
CHECKING_BALANCE = Decimal("5000.00")
SAVINGS_BALANCE = Decimal("12000.00")

# (account_key, days_ago, type, direction, amount, category, description)
# Net effect per account must equal the configured balance exactly:
#   CHECKING: +5500 +410 -320.75 -450 -129.25 -10      = 5000.00
#   SAVINGS:  +14000 -1500 -500                        = 12000.00
_TX_PLAN = [
    # CHECKING — salary in, everyday spend
    ("checking", 45, TransactionType.DEPOSIT, TransactionDirection.CREDIT,
     Decimal("5500.00"), "SALARY", "Salary credit — month 1"),
    ("checking", 40, TransactionType.CARD_PAYMENT, TransactionDirection.DEBIT,
     Decimal("320.75"), "GROCERIES", "Carrefour weekly groceries"),
    ("checking", 35, TransactionType.WITHDRAWAL, TransactionDirection.DEBIT,
     Decimal("450.00"), "CASH", "ATM cash withdrawal"),
    ("checking", 30, TransactionType.CARD_PAYMENT, TransactionDirection.DEBIT,
     Decimal("129.25"), "PHARMACY", "Pharmacy card payment"),
    ("checking", 25, TransactionType.FEE, TransactionDirection.DEBIT,
     Decimal("10.00"), "FEES", "Monthly account maintenance fee"),
    ("checking", 20, TransactionType.DEPOSIT, TransactionDirection.CREDIT,
     Decimal("410.00"), "SALARY", "Salary credit — month 2 (partial shown)"),
    # SAVINGS — allocation in, one withdrawal, one fee
    ("savings", 45, TransactionType.DEPOSIT, TransactionDirection.CREDIT,
     Decimal("14000.00"), "SAVINGS", "Savings allocation transfer-in"),
    ("savings", 15, TransactionType.WITHDRAWAL, TransactionDirection.DEBIT,
     Decimal("1500.00"), "SAVINGS", "Partial savings withdrawal"),
    ("savings", 10, TransactionType.FEE, TransactionDirection.DEBIT,
     Decimal("500.00"), "FEES", "Annual savings custody fee"),
]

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


def _get_or_create_role(session: Session) -> Role:
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT,
                    description="Retail banking client (E2E seed)")
        session.add(role)
        session.flush()
        print("Created role BANKING_CLIENT")
    return role


def _get_or_create_user(session: Session, role: Role,
                        email: str, password: str) -> tuple[User, bool]:
    user = session.scalar(select(User).where(User.email == email))
    if user is not None:
        print(f"User exists, reusing: {email} (id={user.id})")
        return user, False
    user = User(
        email=email,
        password_hash=hash_password(password),  # Argon2id — never plaintext
        role_id=role.id,
        is_active=True,
    )
    session.add(user)
    session.flush()
    print(f"Created user: {email} (id={user.id})")
    return user, True


def _get_or_create_customer(session: Session, user: User,
                            pdi: str, first: str, last: str) -> Customer:
    customer = session.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is not None:
        print(f"Customer exists, reusing: pdi={customer.pdi} (id={customer.id})")
        return customer
    # pdi is globally unique — guard against collision with another user
    clash = session.scalar(select(Customer).where(Customer.pdi == pdi))
    if clash is not None:
        _fail(f"PDI '{pdi}' already belongs to customer {clash.id}.")
    customer = Customer(
        user_id=user.id, pdi=pdi, first_name=first, last_name=last,
        phone="+21620000000", address="E2E Test Address",
    )
    session.add(customer)
    session.flush()
    print(f"Created customer: pdi={pdi} (id={customer.id})")
    return customer


def _get_or_create_account(session: Session, customer: Customer,
                           number: str, account_type: AccountType,
                           balance: Decimal) -> Account:
    account = session.scalar(
        select(Account).where(Account.account_number == number))
    if account is not None:
        if account.balance != balance:
            print(
                f"WARNING: account {number} exists with balance "
                f"{account.balance}, expected {balance} — left unchanged."
            )
        else:
            print(f"Account exists, reusing: {number} "
                  f"(balance={account.balance})")
        return account
    account = Account(
        customer_id=customer.id,
        account_number=number,
        account_type=account_type,
        currency="TND",
        balance=balance,
        allow_overdraft=False,
        overdraft_limit=Decimal("0.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add(account)
    session.flush()
    print(f"Created account: {number} type={account_type.value} "
          f"balance={balance} TND (id={account.id})")
    return account


def _seed_transactions(session: Session, accounts: dict[str, Account]) -> int:
    """Insert planned transactions idempotently; verify balance math."""
    now = datetime.now(timezone.utc)
    created = 0
    net: dict[str, Decimal] = {"checking": Decimal("0"),
                               "savings": Decimal("0")}

    for key, days_ago, ttype, direction, amount, category, desc in _TX_PLAN:
        account = accounts[key]
        tx_date = now - timedelta(days=days_ago)
        net[key] += amount if direction == TransactionDirection.CREDIT else -amount

        exists = session.scalar(
            select(Transaction).where(
                Transaction.account_id == account.id,
                Transaction.description == desc,
                Transaction.amount == amount,
            )
        )
        if exists is not None:
            continue
        session.add(Transaction(
            account_id=account.id,
            transaction_type=ttype,
            direction=direction,
            amount=amount,
            currency="TND",
            category=category,
            description=desc,
            transaction_date=tx_date,
            status=TransactionStatus.COMPLETED,
        ))
        created += 1

    # Mathematical consistency proof BEFORE commit.
    expected = {"checking": CHECKING_BALANCE, "savings": SAVINGS_BALANCE}
    for key, target in expected.items():
        if net[key] != target:
            _fail(
                f"Seed plan inconsistent: {key} net={net[key]} "
                f"but balance target={target}. Fix _TX_PLAN."
            )
    session.flush()
    print(f"Transactions: {created} created "
          f"(net checking={net['checking']}, savings={net['savings']} — "
          "matches configured balances)")
    return created


def main() -> None:
    _enforce_safety_guards()

    email = os.getenv("E2E_CUSTOMER_EMAIL", "").strip()
    password = os.getenv("E2E_CUSTOMER_PASSWORD", "")
    if not email:
        _fail("E2E_CUSTOMER_EMAIL is required.")
    if len(password) < 8:
        _fail("E2E_CUSTOMER_PASSWORD is required (min 8 chars).")

    pdi = os.getenv("E2E_CUSTOMER_PDI", "PDI-E2E-0001").strip()
    first = os.getenv("E2E_CUSTOMER_FIRST_NAME", "E2E").strip()
    last = os.getenv("E2E_CUSTOMER_LAST_NAME", "Customer").strip()

    session_factory = get_session_factory()
    session: Session = session_factory()
    try:
        with session.begin():
            role = _get_or_create_role(session)
            user, _ = _get_or_create_user(session, role, email, password)
            customer = _get_or_create_customer(
                session, user, pdi, first, last)
            accounts = {
                "checking": _get_or_create_account(
                    session, customer, CHECKING_NUMBER,
                    AccountType.CHECKING, CHECKING_BALANCE),
                "savings": _get_or_create_account(
                    session, customer, SAVINGS_NUMBER,
                    AccountType.SAVINGS, SAVINGS_BALANCE),
            }
            _seed_transactions(session, accounts)
    except SystemExit:
        session.rollback()
        raise
    except Exception as exc:
        session.rollback()
        _fail(f"Seed failed, transaction rolled back: {exc}")
    finally:
        session.close()

    print("\n=== E2E customer ready ===")
    print(f"  email : {email}")
    print(f"  pdi   : {pdi}")
    print(f"  customer_id : {customer.id}")
    print(f"  checking    : {accounts['checking'].account_number} "
          f"{CHECKING_BALANCE} TND (id={accounts['checking'].id})")
    print(f"  savings     : {accounts['savings'].account_number} "
          f"{SAVINGS_BALANCE} TND (id={accounts['savings'].id})")
    print("Login: POST /api/v1/auth/login {email, password}")


if __name__ == "__main__":
    main()
