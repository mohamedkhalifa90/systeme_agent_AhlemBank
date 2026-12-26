"""Centralized API v1 router aggregator.

Mounts all /api/v1 sub-routers in a single place so app/main.py stays minimal
and domain routers remain decoupled.
"""

from fastapi import APIRouter

from app.api.routes.system import router as system_router
from app.identity.router import router as auth_router
from app.banking.accounts.router import router as accounts_router
from app.banking.approvals.router import router as approvals_router
from app.banking.audit.router import router as audit_router
from app.banking.cards.router import router as cards_router
from app.banking.disputes.router import router as disputes_router
from app.banking.transactions.router import router as transactions_router
from app.banking.transfers.router import (
    beneficiaries_router,
    router as transfers_router,
)
from app.memory.short_term.router import router as conversations_router

api_router = APIRouter()

# Core system routes
api_router.include_router(system_router)
api_router.include_router(auth_router)

# Banking domain routers
api_router.include_router(accounts_router)
api_router.include_router(transactions_router)
api_router.include_router(beneficiaries_router)
api_router.include_router(transfers_router)
api_router.include_router(cards_router)
api_router.include_router(disputes_router)
api_router.include_router(approvals_router)
api_router.include_router(audit_router)

# Conversation & memory (Phase 7)
api_router.include_router(conversations_router)
