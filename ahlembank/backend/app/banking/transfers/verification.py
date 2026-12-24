"""Deterministic business verification rules for bank transfers.

Framework-agnostic and independent of database queries / LLMs / agents.
"""

from __future__ import annotations

from decimal import Decimal

from app.banking.accounts.models import Account
from app.banking.transfers.models import Transfer, TransferStatus
from app.banking.transfers.schemas import TransferConfirmRequest
from app.core.exceptions import ConflictError, ValidationError

ALLOWED_TRANSFER_TRANSITIONS: dict[TransferStatus, frozenset[TransferStatus]] = {
    TransferStatus.DRAFT: frozenset(
        {
            TransferStatus.PENDING_CLIENT_CONFIRMATION,
            TransferStatus.CANCELLED,
            TransferStatus.REJECTED,
        }
    ),
    TransferStatus.PENDING_CLIENT_CONFIRMATION: frozenset(
        {
            TransferStatus.CONFIRMED,
            TransferStatus.CANCELLED,
            TransferStatus.REJECTED,
            TransferStatus.EXPIRED,
        }
    ),
    TransferStatus.CONFIRMED: frozenset(
        {
            TransferStatus.EXECUTED,
            TransferStatus.FAILED,
        }
    ),
    TransferStatus.EXECUTED: frozenset(),
    TransferStatus.REJECTED: frozenset(),
    TransferStatus.CANCELLED: frozenset(),
    TransferStatus.FAILED: frozenset(),
    TransferStatus.EXPIRED: frozenset(),
}


def calculate_available_balance(account: Account) -> Decimal:
    """Compute spendable balance respecting account overdraft configuration."""
    if account.allow_overdraft:
        return account.balance + account.overdraft_limit
    return account.balance


def validate_transfer_transition(
    current_status: TransferStatus,
    target_status: TransferStatus,
) -> None:
    """Ensure a transfer status transition respects the Phase 1 lifecycle."""
    allowed = ALLOWED_TRANSFER_TRANSITIONS.get(current_status, frozenset())
    if target_status not in allowed:
        raise ConflictError(
            f"Invalid transfer transition from {current_status.value} to {target_status.value}."
        )


def verify_confirmation_binding(
    transfer: Transfer,
    confirmation: TransferConfirmRequest,
) -> None:
    """Ensure explicit confirmation matches the exact persisted transfer details."""
    mismatches: list[str] = []
    if confirmation.confirmation_version != transfer.confirmation_version:
        mismatches.append("confirmation_version")
    if confirmation.source_account_id != transfer.source_account_id:
        mismatches.append("source_account_id")
    if confirmation.beneficiary_id != transfer.beneficiary_id:
        mismatches.append("beneficiary_id")
    if confirmation.amount != transfer.amount:
        mismatches.append("amount")
    if confirmation.currency != transfer.currency:
        mismatches.append("currency")

    if mismatches:
        raise ConflictError(
            "Confirmation details do not match the prepared transfer.",
            details={"mismatched_fields": mismatches},
        )


def verify_sufficient_balance(account: Account, amount: Decimal) -> None:
    """Verify the source account has enough available balance for the transfer."""
    if amount <= Decimal("0"):
        raise ValidationError("Transfer amount must be strictly positive.")
    available = calculate_available_balance(account)
    if available < amount:
        raise ValidationError("Insufficient available balance for this transfer.")


def mask_account_number(account_number: str) -> str:
    """Mask an account number for safe audit logging (retain last 4 chars only)."""
    if len(account_number) <= 4:
        return "*" * len(account_number)
    return f"***{account_number[-4:]}"
