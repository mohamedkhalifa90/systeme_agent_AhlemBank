"""Initial AhlemBank schema (15 entities + audit_logs immutability trigger)

Revision ID: 20261224_0001
Revises:
Create Date: 2026-12-24 16:25:00

"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "20261224_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Native PostgreSQL enum definitions
role_name_enum = postgresql.ENUM(
    "BANKING_CLIENT",
    "BANKING_ADMIN",
    "SYSTEM_ADMIN",
    name="role_name",
    create_type=False,
)
account_type_enum = postgresql.ENUM(
    "CHECKING",
    "SAVINGS",
    name="account_type",
    create_type=False,
)
account_status_enum = postgresql.ENUM(
    "ACTIVE",
    "FROZEN",
    "CLOSED",
    name="account_status",
    create_type=False,
)
transfer_status_enum = postgresql.ENUM(
    "DRAFT",
    "PENDING_CLIENT_CONFIRMATION",
    "CONFIRMED",
    "EXECUTED",
    "REJECTED",
    "CANCELLED",
    "FAILED",
    "EXPIRED",
    name="transfer_status",
    create_type=False,
)
transaction_type_enum = postgresql.ENUM(
    "TRANSFER",
    "CARD_PAYMENT",
    "DEPOSIT",
    "WITHDRAWAL",
    "FEE",
    "ADJUSTMENT",
    name="transaction_type",
    create_type=False,
)
transaction_direction_enum = postgresql.ENUM(
    "DEBIT",
    "CREDIT",
    name="transaction_direction",
    create_type=False,
)
transaction_status_enum = postgresql.ENUM(
    "PENDING",
    "COMPLETED",
    "FAILED",
    "REVERSED",
    name="transaction_status",
    create_type=False,
)
card_type_enum = postgresql.ENUM(
    "DEBIT",
    "CREDIT",
    "PREPAID",
    name="card_type",
    create_type=False,
)
card_status_enum = postgresql.ENUM(
    "ACTIVE",
    "BLOCKED",
    name="card_status",
    create_type=False,
)
card_request_type_enum = postgresql.ENUM(
    "BLOCK",
    "UNBLOCK",
    name="card_request_type",
    create_type=False,
)
card_request_status_enum = postgresql.ENUM(
    "REQUESTED",
    "PENDING_ADMIN_APPROVAL",
    "APPROVED",
    "EXECUTED",
    "REJECTED",
    "CANCELLED",
    "FAILED",
    name="card_request_status",
    create_type=False,
)
dispute_status_enum = postgresql.ENUM(
    "DRAFT",
    "PENDING_ADMIN_APPROVAL",
    "APPROVED",
    "REGISTERED",
    "REJECTED",
    "CANCELLED",
    "FAILED",
    name="dispute_status",
    create_type=False,
)
approval_decision_enum = postgresql.ENUM(
    "APPROVED",
    "REJECTED",
    name="approval_decision",
    create_type=False,
)
message_role_enum = postgresql.ENUM(
    "USER",
    "ASSISTANT",
    "SYSTEM",
    name="message_role",
    create_type=False,
)

ALL_ENUMS = (
    role_name_enum,
    account_type_enum,
    account_status_enum,
    transfer_status_enum,
    transaction_type_enum,
    transaction_direction_enum,
    transaction_status_enum,
    card_type_enum,
    card_status_enum,
    card_request_type_enum,
    card_request_status_enum,
    dispute_status_enum,
    approval_decision_enum,
    message_role_enum,
)


def upgrade() -> None:
    """Create all 15 AhlemBank tables, enums, constraints, indexes, and audit trigger."""
    bind = op.get_bind()
    for enum_type in ALL_ENUMS:
        enum_type.create(bind, checkfirst=True)

    # 1. roles
    op.create_table(
        "roles",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", role_name_enum, nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_roles"),
        sa.UniqueConstraint("name", name="uq_roles_name"),
    )

    # 2. users
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("role_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(email) <> ''", name="email_not_blank"),
        sa.CheckConstraint("btrim(password_hash) <> ''", name="password_hash_not_blank"),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], name="fk_users_role_id_roles", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_role_id", "users", ["role_id"], unique=False)

    # 3. customers
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("pdi", sa.String(length=64), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=False),
        sa.Column("last_name", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(pdi) <> ''", name="pdi_not_blank"),
        sa.CheckConstraint("btrim(first_name) <> ''", name="first_name_not_blank"),
        sa.CheckConstraint("btrim(last_name) <> ''", name="last_name_not_blank"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_customers_user_id_users", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_customers"),
    )
    op.create_index("ix_customers_user_id", "customers", ["user_id"], unique=True)
    op.create_index("ix_customers_pdi", "customers", ["pdi"], unique=True)

    # 4. refresh_tokens
    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(token_hash) <> ''", name="token_hash_not_blank"),
        sa.CheckConstraint("expires_at > created_at", name="expires_after_created"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_refresh_tokens_user_id_users", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_tokens"),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"], unique=False)
    op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True)
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"], unique=False)

    # 5. accounts
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("account_number", sa.String(length=34), nullable=False),
        sa.Column("account_type", account_type_enum, nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="TND", nullable=False),
        sa.Column("balance", sa.Numeric(precision=18, scale=2), server_default="0.00", nullable=False),
        sa.Column("allow_overdraft", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("overdraft_limit", sa.Numeric(precision=18, scale=2), server_default="0.00", nullable=False),
        sa.Column("status", account_status_enum, server_default="ACTIVE", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(account_number) <> ''", name="account_number_not_blank"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso_format"),
        sa.CheckConstraint("overdraft_limit >= 0", name="overdraft_limit_non_negative"),
        sa.CheckConstraint(
            "(allow_overdraft = false AND overdraft_limit = 0 AND balance >= 0) "
            "OR (allow_overdraft = true AND balance >= -overdraft_limit)",
            name="balance_respects_overdraft_rule",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_accounts_customer_id_customers", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_accounts"),
    )
    op.create_index("ix_accounts_customer_id", "accounts", ["customer_id"], unique=False)
    op.create_index("ix_accounts_account_number", "accounts", ["account_number"], unique=True)

    # 6. beneficiaries
    op.create_table(
        "beneficiaries",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("bank_name", sa.String(length=150), nullable=False),
        sa.Column("account_number", sa.String(length=34), nullable=False),
        sa.Column("is_internal", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("internal_account_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="name_not_blank"),
        sa.CheckConstraint("btrim(bank_name) <> ''", name="bank_name_not_blank"),
        sa.CheckConstraint("btrim(account_number) <> ''", name="account_number_not_blank"),
        sa.CheckConstraint(
            "(is_internal = true) OR (internal_account_id IS NULL)",
            name="external_beneficiary_no_internal_account",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_beneficiaries_customer_id_customers", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["internal_account_id"], ["accounts.id"], name="fk_beneficiaries_internal_account_id_accounts", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_beneficiaries"),
        sa.UniqueConstraint("customer_id", "account_number", "bank_name", name="uq_beneficiaries_customer_account_bank"),
    )
    op.create_index("ix_beneficiaries_customer_id", "beneficiaries", ["customer_id"], unique=False)
    op.create_index("ix_beneficiaries_account_number", "beneficiaries", ["account_number"], unique=False)
    op.create_index("ix_beneficiaries_internal_account_id", "beneficiaries", ["internal_account_id"], unique=False)

    # 7. transfers
    op.create_table(
        "transfers",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_account_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("beneficiary_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("amount", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="TND", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", transfer_status_enum, server_default="DRAFT", nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("confirmation_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("beneficiary_snapshot_name", sa.String(length=150), nullable=False),
        sa.Column("beneficiary_snapshot_bank_name", sa.String(length=150), nullable=False),
        sa.Column("beneficiary_snapshot_account_number", sa.String(length=34), nullable=False),
        sa.Column("beneficiary_snapshot_is_internal", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso_format"),
        sa.CheckConstraint("btrim(idempotency_key) <> ''", name="idempotency_key_not_blank"),
        sa.CheckConstraint("confirmation_version >= 1", name="confirmation_version_positive"),
        sa.CheckConstraint("btrim(beneficiary_snapshot_name) <> ''", name="snapshot_name_not_blank"),
        sa.CheckConstraint("btrim(beneficiary_snapshot_bank_name) <> ''", name="snapshot_bank_name_not_blank"),
        sa.CheckConstraint("btrim(beneficiary_snapshot_account_number) <> ''", name="snapshot_account_number_not_blank"),
        sa.CheckConstraint(
            "(status NOT IN ('CONFIRMED', 'EXECUTED')) OR (confirmed_at IS NOT NULL)",
            name="confirmed_requires_timestamp",
        ),
        sa.CheckConstraint(
            "(status <> 'EXECUTED') OR (executed_at IS NOT NULL)",
            name="executed_requires_timestamp",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_transfers_customer_id_customers", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_account_id"], ["accounts.id"], name="fk_transfers_source_account_id_accounts", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["beneficiary_id"], ["beneficiaries.id"], name="fk_transfers_beneficiary_id_beneficiaries", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_transfers"),
    )
    op.create_index("ix_transfers_customer_id", "transfers", ["customer_id"], unique=False)
    op.create_index("ix_transfers_source_account_id", "transfers", ["source_account_id"], unique=False)
    op.create_index("ix_transfers_beneficiary_id", "transfers", ["beneficiary_id"], unique=False)
    op.create_index("ix_transfers_status", "transfers", ["status"], unique=False)
    op.create_index("ix_transfers_idempotency_key", "transfers", ["idempotency_key"], unique=True)

    # 8. transactions
    op.create_table(
        "transactions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("account_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("transfer_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("transaction_type", transaction_type_enum, nullable=False),
        sa.Column("direction", transaction_direction_enum, nullable=False),
        sa.Column("amount", sa.Numeric(precision=18, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="TND", nullable=False),
        sa.Column("category", sa.String(length=80), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "transaction_date",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("status", transaction_status_enum, server_default="COMPLETED", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="amount_positive"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso_format"),
        sa.CheckConstraint("btrim(description) <> ''", name="description_not_blank"),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name="fk_transactions_account_id_accounts", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["transfer_id"], ["transfers.id"], name="fk_transactions_transfer_id_transfers", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_transactions"),
    )
    op.create_index("ix_transactions_account_id", "transactions", ["account_id"], unique=False)
    op.create_index("ix_transactions_transfer_id", "transactions", ["transfer_id"], unique=False)
    op.create_index("ix_transactions_category", "transactions", ["category"], unique=False)
    op.create_index("ix_transactions_transaction_date", "transactions", ["transaction_date"], unique=False)
    op.create_index(
        "ix_transactions_account_id_transaction_date",
        "transactions",
        ["account_id", "transaction_date"],
        unique=False,
    )

    # 9. cards
    op.create_table(
        "cards",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("account_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("masked_number", sa.String(length=19), nullable=False),
        sa.Column("card_type", card_type_enum, nullable=False),
        sa.Column("expiration_month", sa.SmallInteger(), nullable=False),
        sa.Column("expiration_year", sa.SmallInteger(), nullable=False),
        sa.Column("status", card_status_enum, server_default="ACTIVE", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            r"masked_number ~ '^(\*{4} ){3}[0-9]{4}$'",
            name="masked_number_format",
        ),
        sa.CheckConstraint("expiration_month BETWEEN 1 AND 12", name="expiration_month_range"),
        sa.CheckConstraint("expiration_year >= 2000", name="expiration_year_min"),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], name="fk_cards_account_id_accounts", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_cards"),
    )
    op.create_index("ix_cards_account_id", "cards", ["account_id"], unique=False)

    # 10. card_requests
    op.create_table(
        "card_requests",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("card_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("request_type", card_request_type_enum, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", card_request_status_enum, server_default="REQUESTED", nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(reason) <> ''", name="reason_not_blank"),
        sa.ForeignKeyConstraint(["card_id"], ["cards.id"], name="fk_card_requests_card_id_cards", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_card_requests_customer_id_customers", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_card_requests"),
    )
    op.create_index("ix_card_requests_card_id", "card_requests", ["card_id"], unique=False)
    op.create_index("ix_card_requests_customer_id", "card_requests", ["customer_id"], unique=False)
    op.create_index("ix_card_requests_status", "card_requests", ["status"], unique=False)

    # 11. disputes
    op.create_table(
        "disputes",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("transaction_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", dispute_status_enum, server_default="DRAFT", nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(reason) <> ''", name="reason_not_blank"),
        sa.CheckConstraint("btrim(description) <> ''", name="description_not_blank"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_disputes_customer_id_customers", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], name="fk_disputes_transaction_id_transactions", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_disputes"),
    )
    op.create_index("ix_disputes_customer_id", "disputes", ["customer_id"], unique=False)
    op.create_index("ix_disputes_transaction_id", "disputes", ["transaction_id"], unique=False)
    op.create_index("ix_disputes_status", "disputes", ["status"], unique=False)

    # 12. approvals
    op.create_table(
        "approvals",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("card_request_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("dispute_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("decision", approval_decision_enum, nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("approval_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(card_request_id IS NOT NULL AND dispute_id IS NULL) "
            "OR (card_request_id IS NULL AND dispute_id IS NOT NULL)",
            name="exactly_one_target_request",
        ),
        sa.CheckConstraint("approval_version >= 1", name="approval_version_positive"),
        sa.ForeignKeyConstraint(["reviewer_id"], ["users.id"], name="fk_approvals_reviewer_id_users", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["card_request_id"], ["card_requests.id"], name="fk_approvals_card_request_id_card_requests", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["dispute_id"], ["disputes.id"], name="fk_approvals_dispute_id_disputes", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_approvals"),
    )
    op.create_index("ix_approvals_reviewer_id", "approvals", ["reviewer_id"], unique=False)
    op.create_index("ix_approvals_card_request_id", "approvals", ["card_request_id"], unique=False)
    op.create_index("ix_approvals_dispute_id", "approvals", ["dispute_id"], unique=False)

    # 13. conversations
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("customer_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(title) <> ''", name="title_not_blank"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], name="fk_conversations_customer_id_customers", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
    )
    op.create_index("ix_conversations_customer_id", "conversations", ["customer_id"], unique=False)

    # 14. messages
    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role", message_role_enum, nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(content) <> ''", name="content_not_blank"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], name="fk_messages_conversation_id_conversations", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
    )
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"], unique=False)
    op.create_index("ix_messages_created_at", "messages", ["created_at"], unique=False)

    # 15. audit_logs (append-only)
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("entity_type", sa.String(length=100), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(action) <> ''", name="action_not_blank"),
        sa.CheckConstraint("btrim(entity_type) <> ''", name="entity_type_not_blank"),
        sa.CheckConstraint("btrim(entity_id) <> ''", name="entity_id_not_blank"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_audit_logs_actor_user_id_users", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
    )
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"], unique=False)
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"], unique=False)
    op.create_index("ix_audit_logs_entity_type", "audit_logs", ["entity_type"], unique=False)
    op.create_index("ix_audit_logs_entity_id", "audit_logs", ["entity_id"], unique=False)
    op.create_index("ix_audit_logs_entity_type_entity_id", "audit_logs", ["entity_type", "entity_id"], unique=False)
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)

    # Enforce append-only immutability on audit_logs at the PostgreSQL level
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs records are immutable and cannot be modified or deleted';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_immutable
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_log_mutation();
        """
    )


def downgrade() -> None:
    """Drop audit trigger, all 15 tables, and PostgreSQL enum types."""
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_log_mutation();")

    op.drop_table("audit_logs")
    op.drop_table("messages")
    op.drop_table("conversations")
    op.drop_table("approvals")
    op.drop_table("disputes")
    op.drop_table("card_requests")
    op.drop_table("cards")
    op.drop_table("transactions")
    op.drop_table("transfers")
    op.drop_table("beneficiaries")
    op.drop_table("accounts")
    op.drop_table("refresh_tokens")
    op.drop_table("customers")
    op.drop_table("users")
    op.drop_table("roles")

    bind = op.get_bind()
    for enum_type in reversed(ALL_ENUMS):
        enum_type.drop(bind, checkfirst=True)
