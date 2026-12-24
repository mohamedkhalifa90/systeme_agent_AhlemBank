# AhlemBank — Banking Agent System

AhlemBank is a personal portfolio project implementing a conversational banking assistant built on a **multi-agent architecture** with strict backend verification and human-in-the-loop (HITL) controls.

> **Disclaimer:** This project uses **synthetic data and simulated banking operations only**. No real financial transactions or external banking connections are performed. It supports **individual retail customers only**.

## High-Level Architecture

AhlemBank follows a **Monorepo** layout with a **Modular Monolith** backend (no microservices).

- **Multi-Agent Layer (exactly three agents):**
  1. **Coordinator Agent** — understands intent, orchestrates workflows via LangGraph, delegates to specialized agents, and synthesizes responses.
  2. **Account Intelligence Agent** — handles account consultation, balances, transaction history, and spending analysis.
  3. **Banking Operations Agent** — prepares transfers, card block/unblock requests, and transaction disputes.
- **Core Architectural Constraints:**
  - Agents must never bypass backend banking services or authorize sensitive operations.
  - **PostgreSQL** is the source of truth for business data.
  - **Redis** is used solely for temporary state and caching.
  - **Bank transfers** require explicit client confirmation before simulated execution.
  - **Card operations and disputes** require **Banking Administrator** approval.
  - **System Administrator** and **Banking Administrator** have separate responsibilities.

## Main Technologies

- **Frontend:** Next.js, TypeScript (separate `client-app` and `admin-app` applications)
- **Backend:** Python, FastAPI (modular monolith)
- **Agent Orchestration:** LangGraph
- **Tool Integration:** Model Context Protocol (MCP)
- **Database:** PostgreSQL
- **Cache / Temporary State:** Redis
- **Containers & Monitoring:** Docker Compose, Prometheus, Grafana

## Repository Organization

```text
ahlembank/
├── frontend/
│   ├── client-app/          # Next.js (TypeScript) retail client application
│   └── admin-app/           # Next.js (TypeScript) banking & system admin application
├── backend/
│   ├── app/                 # Modular monolith FastAPI application
│   └── migrations/          # Database migrations (Phase 3+)
├── infrastructure/
│   ├── docker/              # Postgres and Redis container setup
│   ├── prometheus/          # Metrics scraping configuration
│   └── grafana/             # Dashboards
├── datasets/
│   ├── synthetic_banking_data/
│   ├── golden_dataset/
│   └── evaluation_results/
├── tests/                   # Unit, integration, security, agents, mcp, workflows
├── docs/                    # Phase documents, architecture notes, API docs
├── .env.example
├── .gitignore
├── docker-compose.yml
└── README.md
```

## Project Status

Initial project structure created. **Phase 3: Database Design & Backend Foundation** has not started yet.
