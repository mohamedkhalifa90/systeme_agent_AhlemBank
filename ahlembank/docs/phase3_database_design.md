# AhlemBank — Phase 3: Database Design & Backend Foundation

**Status:** Implemented (Alembic initial migration & FastAPI foundation ready; live PostgreSQL migration execution depends on local `.env` credentials)  
**Architecture:** Monorepo · Modular Monolith · Code-First (SQLAlchemy 2.0 + Alembic + PostgreSQL)  
**Scope:** Simulated retail banking only — no real banking connections or financial transactions.

---

## 1. Entity Count & Reconciliation with Earlier Estimate

The Phase 3 specification mentioned an earlier estimate of **16 entities**, then enumerated **15 concrete entities**. Per the specification (*"Do not invent a sixteenth entity"*), this design implements exactly **15 SQLAlchemy models**:

| # | Domain / Module | Model | Table |
|---|---|---|---|
| 1 | `app/identity/models.py` | `Role` | `roles` |
| 2 | `app/identity/models.py` | `User` | `users` |
| 3 | `app/identity/models.py` | `Customer` | `customers` |
| 4 | `app/identity/models.py` | `RefreshToken` | `refresh_tokens` |
| 5 | `app/banking/accounts/models.py` | `Account` | `accounts` |
| 6 | `app/banking/transfers/models.py` | `Beneficiary` | `beneficiaries` |
| 7 | `app/banking/transfers/models.py` | `Transfer` | `transfers` |
| 8 | `app/banking/transactions/models.py` | `Transaction` | `transactions` |
| 9 | `app/banking/cards/models.py` | `Card` | `cards` |
| 10 | `app/banking/cards/models.py` | `CardRequest` | `card_requests` |
| 11 | `app/banking/disputes/models.py` | `Dispute` | `disputes` |
| 12 | `app/banking/approvals/models.py` | `Approval` | `approvals` |
| 13 | `app/memory/short_term/models.py` | `Conversation` | `conversations` |
| 14 | `app/memory/short_term/models.py` | `Message` | `messages` |
| 15 | `app/banking/audit/models.py` | `AuditLog` | `audit_logs` |

All models are registered centrally in `backend/app/core/model_registry.py` so Alembic discovers the complete `Base.metadata` without circular imports.

---

## 2. General Design Conventions

- **Primary Keys:** UUID (`Uuid(as_uuid=True)` — native PostgreSQL `UUID`), generated with `uuid.uuid4`.
- **Monetary Values:** `Numeric(18, 2)` / Python `Decimal` — never floating-point types.
- **Currency:** ISO-4217 uppercase 3-letter code validated with `CHECK (currency ~ '^[A-Z]{3}$')` (default `TND`).
- **Timestamps:** Timezone-aware (`DateTime(timezone=True)` / PostgreSQL `TIMESTAMPTZ`) with `server_default=func.now()`.
- **Enums:** Native PostgreSQL enum types (`role_name`, `account_type`, `account_status`, `transfer_status`, `transaction_type`, `transaction_direction`, `transaction_status`, `card_type`, `card_status`, `card_request_type`, `card_request_status`, `dispute_status`, `approval_decision`, `message_role`).
- **Referential Integrity:** Explicit foreign keys using `ON DELETE RESTRICT` for banking, customer, and audit records (preserving historical data); `ON DELETE CASCADE` only for `refresh_tokens.user_id` and `messages.conversation_id`.
- **Constraint Naming:** Deterministic SQLAlchemy `MetaData(naming_convention=...)` prefixes (`pk_`, `fk_`, `uq_`, `ix_`, `ck_`).

---

## 3. Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    ROLES ||--o{ USERS : assigns
    USERS ||--o| CUSTOMERS : identifies
    USERS ||--o{ REFRESH_TOKENS : owns
    USERS ||--o{ APPROVALS : reviews
    USERS ||--o{ AUDIT_LOGS : performs

    CUSTOMERS ||--o{ ACCOUNTS : holds
    CUSTOMERS ||--o{ BENEFICIARIES : saves
    CUSTOMERS ||--o{ TRANSFERS : initiates
    CUSTOMERS ||--o{ CARD_REQUESTS : submits
    CUSTOMERS ||--o{ DISPUTES : files
    CUSTOMERS ||--o{ CONVERSATIONS : starts

    ACCOUNTS ||--o{ TRANSACTIONS : records
    ACCOUNTS ||--o{ CARDS : links
    ACCOUNTS ||--o{ TRANSFERS : "source account"
    ACCOUNTS ||--o{ BENEFICIARIES : "optional internal target"

    BENEFICIARIES ||--o{ TRANSFERS : targets
    TRANSFERS ||--o{ TRANSACTIONS : generates

    CARDS ||--o{ CARD_REQUESTS : "subject of"
    TRANSACTIONS ||--o{ DISPUTES : "subject of"

    CARD_REQUESTS ||--o{ APPROVALS : "reviewed by (exclusive)"
    DISPUTES ||--o{ APPROVALS : "reviewed by (exclusive)"

    CONVERSATIONS ||--o{ MESSAGES : contains
```

---

## 4. Main Relationships

- **Role → User (1:N):** Each `User` has one role (`BANKING_CLIENT`, `BANKING_ADMIN`, or `SYSTEM_ADMIN`), separating retail customers, banking approvers, and system administrators.
- **User ↔ Customer (1:1):** A `Customer` is linked uniquely to one authenticated `User` (`customers.user_id UNIQUE`). Admin users do not require a `Customer` row. Each `Customer` carries a unique `pdi` (Provider Identifier).
- **User → RefreshToken (1:N):** Stores SHA-256/bcrypt token hashes only (`token_hash UNIQUE`), expiration, and revocation timestamps.
- **Customer → Account (1:N):** Individual retail customer ownership of checking and savings accounts.
- **Customer → Beneficiary (1:N):** Saved internal (`is_internal = true`, optional `internal_account_id`) and external (`is_internal = false`, `internal_account_id IS NULL`) transfer recipients.
- **Transfer ↔ Transaction (1:N optional):** Kept deliberately separate:
  - `Transfer` tracks the business workflow (`DRAFT → PENDING_CLIENT_CONFIRMATION → CONFIRMED → EXECUTED`, plus `REJECTED`, `CANCELLED`, `FAILED`, `EXPIRED`).
  - `Transaction` records actual ledger movements (`DEBIT` / `CREDIT`).
  - On simulated execution (Phase 4 service layer, atomic SQL transaction): always record a `DEBIT` on `source_account_id`; record a `CREDIT` on the destination account **only if** the beneficiary is an internal AhlemBank account (`is_internal = true`).
  - `Transfer` stores an immutable snapshot of beneficiary details (`beneficiary_snapshot_*`) captured at preparation time.
- **Card & CardRequest:** `Card` stores masked numbers only (`**** **** **** 1234`) and keeps its operational state (`ACTIVE`, `BLOCKED`) independent of `CardRequest` workflow status (`REQUESTED → PENDING_ADMIN_APPROVAL → APPROVED → EXECUTED`).
- **Transaction → Dispute (1:N):** A customer can dispute a recorded transaction (`DRAFT → PENDING_ADMIN_APPROVAL → APPROVED → REGISTERED`).
- **Approval (exclusive polymorphic FK):** References the reviewing `User` (`reviewer_id`) and **exactly one** of `card_request_id` or `dispute_id`, enforced by a database `CHECK` constraint. Includes `approval_version` to support approval history/versioning.
- **Conversation → Message (1:N):** Persists conversational history in PostgreSQL per Phase 2 Section 9.3.
- **AuditLog:** Append-only trail linking an optional `actor_user_id` (`NULL` allowed for system-originated events) to `action`, `entity_type`, `entity_id`, and structured `JSONB` `details`. A PostgreSQL `BEFORE UPDATE OR DELETE` trigger prevents casual modification or deletion.

---

## 5. Key Database Constraints & Indexes

### Unique Constraints
- `roles.name`
- `users.email`
- `customers.user_id`, `customers.pdi`
- `refresh_tokens.token_hash`
- `accounts.account_number`
- `beneficiaries (customer_id, account_number, bank_name)`
- `transfers.idempotency_key`

### Check Constraints
- **Accounts:** `currency ~ '^[A-Z]{3}$'`, `overdraft_limit >= 0`, `(allow_overdraft = false AND overdraft_limit = 0 AND balance >= 0) OR (allow_overdraft = true AND balance >= -overdraft_limit)`
- **Beneficiaries:** `(is_internal = true) OR (internal_account_id IS NULL)`
- **Transfers:** `amount > 0`, `currency ~ '^[A-Z]{3}$'`, `confirmation_version >= 1`, `(status NOT IN ('CONFIRMED', 'EXECUTED')) OR (confirmed_at IS NOT NULL)`, `(status <> 'EXECUTED') OR (executed_at IS NOT NULL)`
- **Transactions:** `amount > 0`, `currency ~ '^[A-Z]{3}$'`
- **Cards:** `masked_number ~ '^(\*{4} ){3}[0-9]{4}$'`, `expiration_month BETWEEN 1 AND 12`, `expiration_year >= 2000`
- **Approvals:** `(card_request_id IS NOT NULL AND dispute_id IS NULL) OR (card_request_id IS NULL AND dispute_id IS NOT NULL)`, `approval_version >= 1`
- **RefreshTokens:** `expires_at > created_at`
- Non-blank string checks (`btrim(...) <> ''`) on key identifiers and text fields.

### Notable Composite & Single-Column Indexes
- All foreign key columns are indexed.
- Business identifiers indexed: `users.email`, `customers.pdi`, `refresh_tokens.token_hash`, `accounts.account_number`, `beneficiaries.account_number`, `transfers.idempotency_key`.
- Query-path indexes: `transactions(account_id, transaction_date)`, `transactions.category`, `transfers.status`, `card_requests.status`, `disputes.status`, `audit_logs(entity_type, entity_id)`, `audit_logs.created_at`, `messages.created_at`.

### Immutability Trigger (PostgreSQL)
- Function `prevent_audit_log_mutation()` + trigger `trg_audit_logs_immutable` (`BEFORE UPDATE OR DELETE ON audit_logs`) raises an exception on mutation or deletion attempts.

---

## 6. Rules Delegated to Phase 4 Backend Services

Database constraints alone cannot enforce cross-row or actor-role rules; the following must be enforced transactionally in future backend services:

1. Customer ownership verification (e.g., `Transfer.source_account` belongs to `Transfer.customer`, `CardRequest.card.account.customer == CardRequest.customer`, `Dispute.transaction.account.customer == Dispute.customer`).
2. Transfer state transition matrix and invalidating `confirmed_at` / incrementing `confirmation_version` whenever transfer details change (BR-06).
3. Verifying `Approval.reviewer` holds role `BANKING_ADMIN` (never `BANKING_CLIENT` or `SYSTEM_ADMIN`).
4. Atomic balance update + ledger `Transaction` insertion (`DEBIT` always; `CREDIT` only when `beneficiary_snapshot_is_internal` is `true`).
5. Idempotency replay handling (returning the existing transfer outcome instead of double-executing).

---

## 7. Environment & Migration Commands

1. Copy `.env.example` to `.env` in `ahlembank/` (or `ahlembank/backend/`) and configure PostgreSQL variables (or `DATABASE_URL`).
2. Activate the backend virtual environment:
   ```powershell
   cd ahlembank\backend
   .\.venv\Scripts\Activate.ps1
   ```
3. Apply migrations:
   ```powershell
   alembic upgrade head
   ```
4. Check current revision or generate future migrations:
   ```powershell
   alembic current
   alembic revision --autogenerate -m "describe change"
   ```
5. Run FastAPI (minimal health check server):
   ```powershell
   uvicorn app.main:app --reload
   ```
   - `GET /health` — liveness check
   - `GET /health/db` — PostgreSQL `SELECT 1` readiness check

6. Run tests:
   ```powershell
   cd ahlembank
   backend\.venv\Scripts\pytest.exe tests\unit\test_phase3_foundation.py
   # Live PostgreSQL integration tests (against an isolated migrated test DB):
   $env:TEST_DATABASE_URL="postgresql+psycopg://<user>:<password>@localhost:5432/<test_db>"
   backend\.venv\Scripts\pytest.exe tests\integration\test_phase3_database.py
   ```

---

## 8. Unresolved / Deferred Architectural Decisions

1. **Internal beneficiary linkage:** `Beneficiary.internal_account_id` is nullable even when `is_internal = true` so synthetic/imported records can exist before linking; Phase 4 should decide whether creating an internal beneficiary requires resolving `internal_account_id` immediately.
2. **Multiple approvals per request:** `Approval` permits multiple versioned rows (`approval_version`) per `CardRequest` or `Dispute` to preserve rejection/resubmission history. If the business rule changes to strictly one approval ever, add partial unique indexes on `card_request_id` and `dispute_id`.
3. **Transfer expiry duration:** `Transfer.expires_at` is nullable at the schema level; the TTL policy (e.g. 15 minutes) belongs in Phase 4 configuration/service logic.
4. **Role seeding:** Initial population of `roles` (`BANKING_CLIENT`, `BANKING_ADMIN`, `SYSTEM_ADMIN`) and synthetic data seeding are deferred to Phase 4 / dataset tooling.
5. **AuditLog retention / admin exceptions:** The PostgreSQL trigger blocks `UPDATE` and `DELETE` unconditionally at the application level; archival/retention policy (if required later) should use partitioning or a dedicated privileged maintenance procedure.
6. **pgvector & Redis:** Neither `pgvector` columns nor Redis clients are introduced in Phase 3; both remain planned for later phases per Phase 2.
