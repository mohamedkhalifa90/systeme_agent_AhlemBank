AHLEMBANK
BANKING AGENT SYSTEM
PHASE 0 — PROJECT DEFINITION
FINAL VERSION 1.0
Architecture & Vision

1. Project Overview
1.1. Project Name
Banking Agent System — AhlemBank
1.2. Business Context
AhlemBank est une banque fictive qui souhaite proposer à ses clients un assistant bancaire intelligent reposant sur une architecture multi-agents.

L'objectif est de permettre aux clients d'interagir avec leurs services bancaires en langage naturel, sans devoir naviguer manuellement dans plusieurs interfaces.

Le système doit être capable de comprendre les demandes, consulter les informations bancaires, analyser les transactions et préparer certaines opérations.

Les opérations sensibles sont soumises à des mécanismes de vérification et de validation humaine avant leur exécution.

Le projet utilise exclusivement des données synthétiques et un environnement bancaire simulé.
1.3. Project Vision
Développer un système bancaire intelligent dans lequel plusieurs agents IA collaborent pour fournir une assistance bancaire conversationnelle, tout en garantissant la sécurité, le contrôle humain et la fiabilité des opérations.
1.4. Core Principle
Agents understand and prepare

Compréhension et préparation des demandes

System verifies

Vérification des permissions et règles métier

Human approves when required

Confirmation du client ou approbation administrative

Backend executes

Exécution contrôlée et traçable


Les agents ne disposent pas d'une autorité autonome pour exécuter des opérations bancaires sensibles.
2. Project Objectives
Le projet vise les objectifs suivants :
1. Construire un système multi-agents capable de comprendre les demandes bancaires formulées en langage naturel.
2. Mettre en œuvre une orchestration centralisée avec LangGraph.
3. Utiliser MCP pour connecter les agents aux outils et services bancaires.
4. Permettre aux agents de consulter et d'exploiter les données bancaires.
5. Préparer des opérations bancaires à partir des demandes des clients.
6. Mettre en place une couche indépendante de vérification métier.
7. Intégrer le Human-in-the-Loop pour les opérations sensibles.
8. Garantir la fiabilité, la traçabilité et la sécurité des opérations.
3. Project Scope
3.1. Included Features
Le périmètre Balanced comprend cinq fonctionnalités principales.
ID	Fonctionnalité	Description
F01	Account Consultation	Consultation des comptes et soldes bancaires.
F02	Transaction Intelligence	Consultation et analyse des transactions et dépenses.
F03	Bank Transfers	Préparation et exécution simulée de virements.
F04	Card Management	Préparation des demandes de blocage et déblocage de cartes.
F05	Transaction Disputes	Préparation des réclamations relatives aux transactions.
3.2. Excluded Features
Les fonctionnalités suivantes ne font pas partie du périmètre initial :
- Connexion à de véritables banques.
- Exécution de transactions financières réelles.
- Détection avancée de fraude.
- Scoring de crédit.
- Conseils personnalisés en investissement.
- Automatisation bancaire autonome sans validation.
- Multiplication inutile des agents spécialisés.
4. Multi-Agent Architecture
Le système repose sur exactement trois agents spécialisés.
4.1. Coordinator Agent
Responsabilité : orchestrer le traitement des demandes des clients.

Principales responsabilités :
- Comprendre l'intention du client.
- Identifier la nature de la demande.
- Sélectionner l'agent spécialisé.
- Organiser les différentes étapes du workflow.
- Transmettre le contexte nécessaire.
- Collecter les résultats.
- Formuler la réponse finale.
Limites :
- Ne réalise pas directement les opérations bancaires.
- Ne valide pas les permissions métier.
- Ne peut pas autoriser une opération sensible.
4.2. Account Intelligence Agent
Responsabilité : exploiter les informations relatives aux comptes et transactions.

Principales responsabilités :
- Consulter les soldes bancaires.
- Récupérer les informations des comptes.
- Consulter l'historique des transactions.
- Analyser les dépenses.
- Identifier les catégories de dépenses.
- Générer des synthèses descriptives.
4.3. Banking Operations Agent
Responsabilité : préparer les opérations bancaires demandées par les clients.

Principales responsabilités :
- Préparer les virements.
- Préparer les demandes de blocage et déblocage de cartes.
- Identifier les transactions concernées par une réclamation.
- Préparer les dossiers de réclamation.
- Transmettre les opérations à la couche de vérification.
Limites :
- Ne peut pas approuver ses propres propositions.
- Ne peut pas contourner les règles métier.
- Ne peut pas exécuter directement les opérations sensibles.
5. System Architecture — High-Level
L'architecture générale repose sur les composants suivants :
Client

Conversational Interface — Next.js

Backend API — FastAPI

Coordinator Agent

LangGraph orchestration

Account Intelligence Agent


Banking Operations Agent



MCP Banking Server

Banking tools and services

Verification & Approval Layer

Permissions · Business Rules · HITL

Banking Backend + PostgreSQL

Business data and operations


5.1. Main Technical Components
Component	Technology
Frontend	Next.js
Backend	FastAPI
Agent Orchestration	LangGraph
LLM	Groq API
Input Guardrails	Jev
Tool Integration	MCP
Main Database	PostgreSQL
Vector Search	pgvector, if needed
Session Management	Redis
PII Protection	Microsoft Presidio
Containerization	Docker
5.2. Architectural Principles
- Centralized orchestration through the Coordinator Agent.
- Agents communicate through the orchestrator and shared workflow state.
- MCP provides a standardized interface for accessing banking tools.
- PostgreSQL remains the source of truth for business data.
- Redis handles sessions and temporary workflow state.
- Business verification is independent of the LLM.
- The backend is responsible for executing authorized operations.
6. Banking Workflows
6.1. Account Consultation
Example:

« Quel est le solde de mon compte courant ? »

Workflow:
1. The client submits a request.
2. The Coordinator Agent identifies the intent.
3. The Account Intelligence Agent retrieves the account information.
4. The backend verifies the client's access permissions.
5. The agent returns the account balance.
6. The Coordinator Agent formulates the response.
6.2. Transaction Analysis
Example:

« Analyse mes dépenses de ce mois-ci. »

Workflow:
1. The client submits the request.
2. The Coordinator Agent delegates the task.
3. The Account Intelligence Agent retrieves transactions.
4. Transactions are classified and aggregated.
5. The agent generates a spending summary.
6. The client receives the analysis.
6.3. Bank Transfer
Example:

« Transfère 200 TND à Ahmed. »

Workflow:
1. The Coordinator Agent identifies the request.
2. The Banking Operations Agent retrieves the required beneficiary information.
3. The agent prepares the transfer.
4. The backend checks permissions, beneficiary details, available balance and applicable rules.
5. The system displays the transfer details.
6. The client explicitly confirms.
7. The backend executes the simulated transfer.
8. The operation is recorded and the client receives confirmation.
6.4. Card Management
Example:

« Je veux bloquer ma carte bancaire. »

Workflow:
1. The client submits the request.
2. The Banking Operations Agent identifies the relevant card.
3. The agent prepares the blocking request.
4. The backend verifies the request and permissions.
5. An administrator reviews and approves the request.
6. The backend executes the simulated blocking operation.
7. The operation is recorded.
The same administrative approval principle applies to card unblocking.
6.5. Transaction Dispute
Example:

« Je ne reconnais pas cette transaction. »

Workflow:
1. The client reports the transaction.
2. The Banking Operations Agent identifies the relevant transaction.
3. The agent prepares the dispute request.
4. The backend verifies the transaction and client permissions.
5. An administrator reviews the dispute.
6. Following approval, the dispute is registered.
7. The client receives an update.
7. Business Rules
ID	Business Rule
BR-01	A client can only access their own banking information.
BR-02	Agents cannot bypass backend authorization.
BR-03	Agents can prepare operations but cannot authorize them.
BR-04	Every bank transfer requires explicit client confirmation.
BR-05	Modifying a prepared transfer invalidates its previous confirmation.
BR-06	Card blocking and unblocking require administrative approval.
BR-07	Transaction disputes require administrative approval before registration.
BR-08	The backend verifies permissions and business rules before execution.
BR-09	The same operation must not be executed twice accidentally.
BR-10	All operations and decisions must be traceable.
BR-11	All banking operations take place in a simulated environment.
8. Security, Reliability and Governance
Le système intégrera plusieurs mécanismes de contrôle.

Security
- Authentication and authorization.
- Role-Based Access Control.
- Input validation and guardrails.
- PII detection and redaction.
- Protection against prompt injection.
Reliability
- Idempotency mechanisms.
- SQL transactions.
- Controlled retries.
- Error handling and reconciliation.
- Outbox pattern where appropriate.
Human Control
- Client confirmation for transfers.
- Administrative approval for card operations and disputes.
- Approval versioning.
- Rejection and cancellation handling.
Traceability
- Audit logs.
- Agent execution traces.
- Operation status tracking.
- Approval history.
9. Main Demonstration Scenario
Le scénario principal de démonstration sera un virement bancaire.

Un client demande à AhlemBank de transférer 200 TND à Ahmed.

Le système doit démontrer :
- La compréhension du langage naturel.
- L'orchestration des agents.
- Le choix des outils MCP.
- La récupération des informations bancaires.
- La vérification déterministe des règles métier.
- La confirmation du client.
- L'exécution simulée.
- La traçabilité de l'opération.
Ce scénario permettra de présenter l'interaction complète entre le client, les agents, les outils, le backend et la couche de vérification.
10. Project Constraints
Les contraintes suivantes doivent être respectées pendant le développement :
1. Le projet reste un prototype académique/personnel et non un système bancaire de production.
2. Toutes les données bancaires sont synthétiques.
3. Aucune opération réelle n'est effectuée.
4. Le nombre d'agents reste limité à trois.
5. Les opérations sensibles restent soumises à des validations explicites.
6. L'architecture doit rester modulaire et compréhensible.
7. Les mécanismes techniques doivent être intégrés lorsqu'ils répondent à un besoin réel, sans sur-ingénierie.
11. Project Success Criteria
Le projet sera considéré comme réussi lorsque :
- Les cinq fonctionnalités principales seront opérationnelles.
- Les trois agents collaboreront correctement.
- Les agents utiliseront les outils exposés via MCP.
- Les workflows seront orchestrés par LangGraph.
- Les permissions seront vérifiées par le backend.
- Les virements nécessiteront une confirmation du client.
- Les opérations de cartes et les réclamations nécessiteront une approbation administrative.
- Les opérations seront traçables et protégées contre les doublons.
- Les scénarios pourront être démontrés de bout en bout.
12. Construction Roadmap
Phase	Intitulé	Statut
0	Project Definition	Finalisée
1	Business Process Design	À construire
2	System Architecture & Technical Design	À construire
3	Database Design & Backend Foundation	À construire
4	Banking Backend & Business Logic	À construire
5	MCP Integration	À construire
6	Multi-Agent System Development	À construire
7	Security & Reliability	À construire
8	Frontend Development	À construire
9	Testing, Evaluation & Deployment	À construire
PHASE 0 — COMPLETED

Banking Agent System — AhlemBank
Final Version 1.0
Cette phase constitue la référence du projet. Les phases suivantes devront respecter les décisions, le périmètre et les principes définis dans ce document.