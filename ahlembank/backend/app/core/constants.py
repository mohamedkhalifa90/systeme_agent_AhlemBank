"""Shared application constants and OpenAPI metadata."""

APP_VERSION = "0.1.0"
API_VERSION = "v1"
API_V1_PREFIX = "/api/v1"

# Default confirmation window for prepared bank transfers (minutes)
TRANSFER_CONFIRMATION_TTL_MINUTES = 15

OPENAPI_TAGS: list[dict[str, str]] = [
    {"name": "Health", "description": "Service liveness and database readiness checks."},
    {"name": "System", "description": "Non-sensitive API status and version information."},
    {"name": "Accounts", "description": "Retail bank account consultation endpoints."},
    {"name": "Transactions", "description": "Transaction history consultation endpoints."},
    {"name": "Beneficiaries", "description": "Saved transfer beneficiary management endpoints."},
    {"name": "Transfers", "description": "Simulated bank transfer preparation, confirmation, and cancellation."},
    {"name": "Cards", "description": "Card management and request endpoints (future phase)."},
    {"name": "Disputes", "description": "Transaction dispute endpoints (future phase)."},
    {"name": "Approvals", "description": "Banking Administrator approval endpoints (future phase)."},
    {"name": "Audit", "description": "Audit log consultation endpoints (future phase)."},
]
