"""Central SQLAlchemy model registration for Alembic metadata discovery.

Import this module (rather than importing models inside core/database.py)
to keep the dependency graph acyclic and guarantee Base.metadata includes all
15 AhlemBank entities.
"""

from app.banking.accounts.models import Account
from app.banking.approvals.models import Approval
from app.banking.audit.models import AuditLog
from app.banking.cards.models import Card, CardRequest
from app.banking.disputes.models import Dispute
from app.banking.transactions.models import Transaction
from app.banking.transfers.models import Beneficiary, Transfer
from app.core.database import Base
from app.identity.models import Customer, RefreshToken, Role, User
from app.memory.short_term.models import Conversation, Message

REGISTERED_MODELS = (
    Role,
    User,
    Customer,
    RefreshToken,
    Account,
    Beneficiary,
    Transfer,
    Transaction,
    Card,
    CardRequest,
    Dispute,
    Approval,
    Conversation,
    Message,
    AuditLog,
)

__all__ = [
    "Base",
    "REGISTERED_MODELS",
    "Role",
    "User",
    "Customer",
    "RefreshToken",
    "Account",
    "Beneficiary",
    "Transfer",
    "Transaction",
    "Card",
    "CardRequest",
    "Dispute",
    "Approval",
    "Conversation",
    "Message",
    "AuditLog",
]
