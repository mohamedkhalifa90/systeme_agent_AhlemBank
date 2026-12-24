"""Phase 4.2 unit tests — Accounts & Transactions read-only API, rules, and isolation."""

from __future__ import annotations

import ast
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.accounts.models import AccountStatus, AccountType
from app.banking.transactions.models import (
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.identity.models import RoleName
from app.main import create_app


class _FakeAccountRepo:
    def __init__(self, accounts):
        self._accounts = accounts

    def list_by_customer(self, customer_id: uuid.UUID):
        return sorted(
            [a for a in self._accounts if a.customer_id == customer_id],
            key=lambda a: (a.created_at, a.id),
        )

    def get_by_id_for_customer(self, account_id: uuid.UUID, customer_id: uuid.UUID):
        return next(
            (a for a in self._accounts if a.id == account_id and a.customer_id == customer_id),
            None,
        )


class _FakeTransactionRepo:
    def __init__(self, transactions, accounts):
        self._accounts_by_id = {a.id: a for a in accounts}
        self._transactions = transactions

    def list_for_customer(
        self,
        *,
        customer_id: uuid.UUID,
        account_id=None,
        start_date=None,
        end_date=None,
        transaction_type=None,
        transaction_status=None,
        page: int = 1,
        page_size: int = 20,
    ):
        matched = [
            tx
            for tx in self._transactions
            if self._accounts_by_id[tx.account_id].customer_id == customer_id
        ]
        if account_id is not None:
            matched = [tx for tx in matched if tx.account_id == account_id]
        if start_date is not None:
            matched = [tx for tx in matched if tx.transaction_date >= start_date]
        if end_date is not None:
            matched = [tx for tx in matched if tx.transaction_date <= end_date]
        if transaction_type is not None:
            matched = [tx for tx in matched if tx.transaction_type == transaction_type]
        if transaction_status is not None:
            matched = [tx for tx in matched if tx.status == transaction_status]

        matched.sort(
            key=lambda tx: (tx.transaction_date, tx.created_at, tx.id),
            reverse=True,
        )
        total = len(matched)
        start = (page - 1) * page_size
        return matched[start : start + page_size], total

    def get_by_id_for_customer(self, transaction_id: uuid.UUID, customer_id: uuid.UUID):
        for tx in self._transactions:
            if (
                tx.id == transaction_id
                and self._accounts_by_id[tx.account_id].customer_id == customer_id
            ):
                return tx
        return None


def _build_dataset():
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
    cust_a = uuid.uuid4()
    cust_b = uuid.uuid4()

    acc_a1 = SimpleNamespace(
        id=uuid.uuid4(),
        customer_id=cust_a,
        account_number="TN5900000000000001",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1250.75"),
        allow_overdraft=False,
        overdraft_limit=Decimal("0.00"),
        status=AccountStatus.ACTIVE,
        created_at=now - timedelta(days=30),
        updated_at=now - timedelta(days=1),
    )
    acc_a2 = SimpleNamespace(
        id=uuid.uuid4(),
        customer_id=cust_a,
        account_number="TN5900000000000002",
        account_type=AccountType.SAVINGS,
        currency="EUR",
        balance=Decimal("500.00"),
        allow_overdraft=False,
        overdraft_limit=Decimal("0.00"),
        status=AccountStatus.ACTIVE,
        created_at=now - timedelta(days=20),
        updated_at=now - timedelta(days=1),
    )
    acc_b1 = SimpleNamespace(
        id=uuid.uuid4(),
        customer_id=cust_b,
        account_number="TN5900000000000099",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("9999.99"),
        allow_overdraft=False,
        overdraft_limit=Decimal("0.00"),
        status=AccountStatus.ACTIVE,
        created_at=now - timedelta(days=10),
        updated_at=now - timedelta(days=1),
    )

    tx_a1_old = SimpleNamespace(
        id=uuid.uuid4(),
        account_id=acc_a1.id,
        transfer_id=None,
        transaction_type=TransactionType.DEPOSIT,
        direction=TransactionDirection.CREDIT,
        amount=Decimal("2000.00"),
        currency="TND",
        category="Salary",
        description="Monthly deposit",
        transaction_date=now - timedelta(days=10),
        status=TransactionStatus.COMPLETED,
        created_at=now - timedelta(days=10),
        updated_at=now - timedelta(days=10),
    )
    tx_a1_mid = SimpleNamespace(
        id=uuid.uuid4(),
        account_id=acc_a1.id,
        transfer_id=None,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("125.50"),
        currency="TND",
        category="Groceries",
        description="Supermarket purchase",
        transaction_date=now - timedelta(days=5),
        status=TransactionStatus.COMPLETED,
        created_at=now - timedelta(days=5),
        updated_at=now - timedelta(days=5),
    )
    tx_a2_new = SimpleNamespace(
        id=uuid.uuid4(),
        account_id=acc_a2.id,
        transfer_id=None,
        transaction_type=TransactionType.FEE,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("12.35"),
        currency="EUR",
        category="Fees",
        description="Account maintenance fee",
        transaction_date=now - timedelta(days=1),
        status=TransactionStatus.PENDING,
        created_at=now - timedelta(days=1),
        updated_at=now - timedelta(days=1),
    )
    tx_b1 = SimpleNamespace(
        id=uuid.uuid4(),
        account_id=acc_b1.id,
        transfer_id=None,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("400.00"),
        currency="TND",
        category="Travel",
        description="Customer B private transaction",
        transaction_date=now,
        status=TransactionStatus.COMPLETED,
        created_at=now,
        updated_at=now,
    )

    return {
        "now": now,
        "cust_a": cust_a,
        "cust_b": cust_b,
        "accounts": [acc_a1, acc_a2, acc_b1],
        "acc_a1": acc_a1,
        "acc_a2": acc_a2,
        "acc_b1": acc_b1,
        "transactions": [tx_a1_old, tx_a1_mid, tx_a2_new, tx_b1],
        "tx_a1_old": tx_a1_old,
        "tx_a1_mid": tx_a1_mid,
        "tx_a2_new": tx_a2_new,
        "tx_b1": tx_b1,
    }


def _make_client(monkeypatch, data, current_user: CurrentUserContext | None):
    from app.banking.accounts import router as accounts_router
    from app.banking.transactions import router as transactions_router

    accounts_repo = _FakeAccountRepo(data["accounts"])
    tx_repo = _FakeTransactionRepo(data["transactions"], data["accounts"])

    monkeypatch.setattr(accounts_router, "AccountRepository", lambda _db: accounts_repo)
    monkeypatch.setattr(transactions_router, "TransactionRepository", lambda _db: tx_repo)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: object()
    if current_user is not None:
        app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(app)


def test_layers_have_no_fastapi_imports_in_repo_and_service() -> None:
    """Repositories and services must stay independent of FastAPI/Starlette."""
    files = [
        BACKEND_DIR / "app" / "banking" / "accounts" / "repository.py",
        BACKEND_DIR / "app" / "banking" / "accounts" / "service.py",
        BACKEND_DIR / "app" / "banking" / "transactions" / "repository.py",
        BACKEND_DIR / "app" / "banking" / "transactions" / "service.py",
    ]
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"fastapi", "starlette"}, path
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"fastapi", "starlette"}, path


def test_endpoints_fail_closed_when_unauthenticated(monkeypatch) -> None:
    """Without auth override, get_current_user fails closed with 401."""
    data = _build_dataset()
    client = _make_client(monkeypatch, data, current_user=None)
    for url in [
        "/api/v1/accounts",
        f"/api/v1/accounts/{data['acc_a1'].id}",
        f"/api/v1/accounts/{data['acc_a1'].id}/balance",
        "/api/v1/transactions",
        f"/api/v1/transactions/{data['tx_a1_mid'].id}",
    ]:
        resp = client.get(url)
        assert resp.status_code == 401, url


def test_admin_without_customer_context_is_forbidden(monkeypatch) -> None:
    """Non-customer roles are rejected with 403 on retail endpoints."""
    data = _build_dataset()
    admin_user = CurrentUserContext(
        user_id=uuid.uuid4(),
        role=RoleName.BANKING_ADMIN.value,
        customer_id=None,
    )
    client = _make_client(monkeypatch, data, current_user=admin_user)
    assert client.get("/api/v1/accounts").status_code == 403
    assert client.get("/api/v1/transactions").status_code == 403


def test_accounts_endpoints_and_ownership_isolation(monkeypatch) -> None:
    """Customer A sees only own accounts/balance with exact Decimal values; B -> 404."""
    data = _build_dataset()
    user_a = CurrentUserContext(
        user_id=uuid.uuid4(),
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=data["cust_a"],
    )
    client = _make_client(monkeypatch, data, current_user=user_a)

    # List returns only A's 2 accounts (never B's)
    listed = client.get("/api/v1/accounts")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 2
    assert {item["id"] for item in body["items"]} == {
        str(data["acc_a1"].id),
        str(data["acc_a2"].id),
    }
    assert "customer_id" not in body["items"][0]

    # Detail returns exact Decimal balance string and currency
    detail = client.get(f"/api/v1/accounts/{data['acc_a1'].id}")
    assert detail.status_code == 200
    dbody = detail.json()
    assert dbody["balance"] == "1250.75"
    assert dbody["currency"] == "TND"
    assert dbody["status"] == "ACTIVE"
    assert dbody["allow_overdraft"] is False
    assert dbody["overdraft_limit"] == "0.00"

    # Balance endpoint
    bal = client.get(f"/api/v1/accounts/{data['acc_a2'].id}/balance")
    assert bal.status_code == 200
    assert bal.json() == {
        "account_id": str(data["acc_a2"].id),
        "balance": "500.00",
        "currency": "EUR",
        "status": "ACTIVE",
    }

    # Customer B's account & balance -> 404 (not 403 to avoid enumeration)
    assert client.get(f"/api/v1/accounts/{data['acc_b1'].id}").status_code == 404
    assert client.get(f"/api/v1/accounts/{data['acc_b1'].id}/balance").status_code == 404
    # Nonexistent account -> 404
    assert client.get(f"/api/v1/accounts/{uuid.uuid4()}").status_code == 404


def test_transactions_endpoints_filters_pagination_and_isolation(monkeypatch) -> None:
    """Customer A can filter/paginate own transactions; B's records are never exposed."""
    data = _build_dataset()
    user_a = CurrentUserContext(
        user_id=uuid.uuid4(),
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=data["cust_a"],
    )
    client = _make_client(monkeypatch, data, current_user=user_a)

    # Default listing: newest first, only A's 3 transactions
    listed = client.get("/api/v1/transactions")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 3
    assert body["total_pages"] == 1
    assert [item["id"] for item in body["items"]] == [
        str(data["tx_a2_new"].id),
        str(data["tx_a1_mid"].id),
        str(data["tx_a1_old"].id),
    ]

    # Filter by own account_id
    by_acc = client.get(f"/api/v1/transactions?account_id={data['acc_a1'].id}")
    assert by_acc.status_code == 200
    assert by_acc.json()["total"] == 2

    # Filter by Customer B's account_id -> empty result (no existence leak)
    by_b = client.get(f"/api/v1/transactions?account_id={data['acc_b1'].id}")
    assert by_b.status_code == 200
    assert by_b.json()["total"] == 0
    assert by_b.json()["items"] == []

    # Filter by type & status
    by_type = client.get("/api/v1/transactions?transaction_type=CARD_PAYMENT")
    assert by_type.status_code == 200
    assert [i["id"] for i in by_type.json()["items"]] == [str(data["tx_a1_mid"].id)]

    by_status = client.get("/api/v1/transactions?transaction_status=PENDING")
    assert by_status.status_code == 200
    assert [i["id"] for i in by_status.json()["items"]] == [str(data["tx_a2_new"].id)]

    # Date range filter
    start = (data["now"] - timedelta(days=6)).isoformat()
    end = (data["now"] - timedelta(days=2)).isoformat()
    by_date = client.get(
        "/api/v1/transactions",
        params={"start_date": start, "end_date": end},
    )
    assert by_date.status_code == 200
    assert [i["id"] for i in by_date.json()["items"]] == [str(data["tx_a1_mid"].id)]

    # Invalid date range -> 422
    bad_range = client.get(
        "/api/v1/transactions",
        params={"start_date": end, "end_date": start},
    )
    assert bad_range.status_code == 422
    assert bad_range.json()["error"]["code"] == "VALIDATION_ERROR"

    # Pagination
    page1 = client.get("/api/v1/transactions?page=1&page_size=2")
    page2 = client.get("/api/v1/transactions?page=2&page_size=2")
    assert page1.status_code == 200 and page2.status_code == 200
    assert page1.json()["total_pages"] == 2
    assert len(page1.json()["items"]) == 2
    assert len(page2.json()["items"]) == 1

    # Invalid pagination bounds -> 422
    assert client.get("/api/v1/transactions?page=0").status_code == 422
    assert client.get("/api/v1/transactions?page_size=101").status_code == 422

    # Transaction detail: own OK, exact Decimal amount
    detail = client.get(f"/api/v1/transactions/{data['tx_a1_mid'].id}")
    assert detail.status_code == 200
    assert detail.json()["amount"] == "125.50"
    assert detail.json()["currency"] == "TND"

    # Customer B's transaction & nonexistent -> 404
    assert client.get(f"/api/v1/transactions/{data['tx_b1'].id}").status_code == 404
    assert client.get(f"/api/v1/transactions/{uuid.uuid4()}").status_code == 404


def test_only_read_only_http_methods_exposed() -> None:
    """Accounts and Transactions expose GET only (no POST/PUT/PATCH/DELETE in Phase 4.2)."""
    app = create_app()
    paths = app.openapi()["paths"]
    for path, ops in paths.items():
        if path.startswith("/api/v1/accounts") or path.startswith("/api/v1/transactions"):
            assert set(ops.keys()) == {"get"}, f"Unexpected methods on {path}: {ops.keys()}"
