AHLEMBANK BANKING AGENT SYSTEM PHASE 2 — SYSTEM ARCHITECTURE & TECHNICAL
DESIGN FINAL VERSION 1.0

============================================================ 1.
ARCHITECTURE OVERVIEW
============================================================

1.1. Architectural Vision

AhlemBank repose sur une architecture modulaire intégrant un système
multi-agents sécurisé, des mécanismes de contrôle indépendants et des
services bancaires simulés.

L’architecture doit permettre aux agents de comprendre les demandes des
clients, de consulter les informations bancaires et de préparer des
opérations, tout en garantissant la sécurité, la vérification métier, la
validation humaine et la traçabilité.

Principes fondamentaux : - Centralized Agent Orchestration. - Logical
Gateway Separation. - Deterministic Business Verification. -
Human-in-the-Loop. - Controlled Memory Management. - Secure Tool
Integration through MCP. - Observability and Cost Management. -
Continuous Evaluation and Benchmarking.

1.2. Architectural Style

Modular Monolith with a Dedicated Agent Layer.

Le backend sera organisé en modules logiques indépendants, sans
multiplier inutilement les microservices.

Les quatre gateways disposeront de responsabilités et d’interfaces
distinctes, mais seront intégrées dans une architecture modulaire
commune.

Le Security Gateway pourra s’appuyer sur des composants d’infrastructure
dédiés.

1.3. Main Architectural Components

1.  Frontend Layer — interfaces client et administrateur.
2.  Security Gateway — protection de l’application et contrôle d’accès.
3.  AI / LLM Gateway — gestion des interactions avec les modèles.
4.  Agent Gateway — contrôle des interactions entre agents.
5.  MCP Gateway — sécurisation des appels aux outils.
6.  Banking Business Layer — services métier et vérifications.
7.  Data & Memory Layer — données bancaires et mémoires.
8.  Observability & Evaluation Layer — suivi, coûts et évaluation.

============================================================ 2.
TECHNOLOGY STACK
============================================================

Component | Technology |
Frontend | Next.js |
Backend | FastAPI |
Agent Orchestration | LangGraph |
LLM Provider | Groq API |
Input Guardrails | Jev |
Tool Integration | MCP |
Main Database | PostgreSQL |
Vector Search | pgvector |
Temporary Storage | Redis |
PII Protection | Microsoft Presidio |
Containerization | Docker Compose |
Distributed Tracing | OpenTelemetry |
Monitoring & Visualization | Prometheus / Grafana |
Trace Visualization | Tempo |
Testing | Pytest |
RAG Evaluation | RAGAS, where applicable |

Les outils seront intégrés selon les besoins réels du projet. Les
composants optionnels ne nécessiteront pas obligatoirement un
déploiement indépendant.

============================================================ 3. GATEWAY
ARCHITECTURE
============================================================

3.1. Logical Gateway Separation

L’architecture comprend quatre gateways logiquement distinctes : -
Security Gateway. - AI / LLM Gateway. - Agent Gateway. - MCP Gateway.

Chaque gateway possède ses propres responsabilités et mécanismes de
contrôle. La séparation est logique et non nécessairement physique.

3.2. Security Gateway

Objectif : protéger l’application, son infrastructure et ses API contre
les accès non autorisés et les attaques.

Security Controls : - Web Application Firewall (WAF). - DDoS
Protection. - Rate Limiting. - Authentication. - Authorization. - API
Security. - Input Validation. - SQL Injection Protection. - Secure
Session Management.

La protection contre les injections SQL repose également sur les
requêtes paramétrées, l’utilisation correcte de l’ORM et les contrôles
côté backend.

3.3. AI / LLM Gateway

Objectif : contrôler les interactions entre l’application et les modèles
de langage.

Input Controls : - Prompt Validation. - Prompt Injection Detection. -
Input Content Safety. - PII Detection and Reduction. - Token Limit. -
Context Validation.

Output Controls : - Output Validation. - Content Safety. - Hallucination
Detection. - Groundedness Verification. - PII Leakage Detection.

Model and Cost Management : - Model Selection. - Model Routing. - Token
Tracking. - Cost Tracking. - Request Limits. - Model Latency Monitoring.

3.4. Agent Gateway

Objectif : contrôler les interactions et les capacités des agents.

Agent Controls : - Agent Input Guardrails. - Agent Output Guardrails. -
Agent Scope Validation. - Agent Authorization. - Agent Handoff
Validation. - Shared State Validation. - Execution Limits. - Loop
Protection.

Chaque agent possède un périmètre fonctionnel défini. L’Account
Intelligence Agent ne doit pas pouvoir préparer des virements, tandis
que le Banking Operations Agent ne peut pas autoriser ses propres
opérations.

3.5. MCP Gateway

Objectif : contrôler l’accès aux outils bancaires exposés via MCP.

Tool Controls : - Tool Discovery Control. - Tool Authorization. - Tool
Input Validation. - Tool Output Validation. - Tool Guardrails. - Tool
Execution Logging. - Tool Rate Limiting.

Les agents accèdent uniquement aux outils correspondant à leurs
responsabilités. Les outils MCP ne doivent pas permettre de contourner
les vérifications métier ou les mécanismes de validation humaine.

3.6. Guardrails Organization

Les guardrails sont organisés en trois catégories transversales :

Input Guardrails : - Scope Validation. - Content Classification. -
Prompt Injection Detection. - PII Detection. - Input Validation.

Output Guardrails : - Content Safety. - Output Validation. -
Hallucination Detection. - Groundedness Check. - PII Leakage Detection.

Tool Guardrails : - Tool Authorization. - Argument Validation. - Tool
Scope Validation. - Tool Output Validation. - Execution Control.

Les contrôles sont répartis entre les gateways selon leur
responsabilité. Ils ne sont pas dupliqués systématiquement dans chaque
composant.

============================================================ 4.
MULTI-AGENT ARCHITECTURE
============================================================

4.1. Centralized Orchestration

Le système utilise LangGraph pour orchestrer les trois agents. Le
Coordinator Agent constitue le point central de coordination. Les agents
spécialisés ne communiquent pas directement entre eux. Les délégations
et échanges de résultats passent par le Coordinator et le workflow
partagé.

4.2. Agent Responsibilities

Coordinator Agent : - Comprendre l’intention du client. - Identifier le
type de demande. - Sélectionner l’agent spécialisé. - Organiser le
workflow. - Transmettre le contexte nécessaire. - Collecter les
résultats. - Construire la réponse finale.

Account Intelligence Agent : - Consulter les comptes et soldes. -
Récupérer les transactions. - Analyser les dépenses. - Produire des
synthèses financières descriptives. - Utiliser les outils bancaires
autorisés.

Banking Operations Agent : - Préparer les virements. - Préparer les
demandes de blocage et déblocage de cartes. - Préparer les
réclamations. - Vérifier les informations nécessaires à la
préparation. - Transmettre les propositions aux mécanismes de contrôle.

Aucun agent ne dispose du pouvoir autonome d’autoriser ou d’exécuter les
opérations sensibles.

4.3. LangGraph Workflow

Node | Responsibility |
START | Réception de la demande. |
Input Guardrails | Vérification de la demande. |
Coordinator | Compréhension et routage. |
Account Intelligence | Consultation et analyse. |
Banking Operations | Préparation des opérations. |
Response Builder | Construction de la réponse. |
END | Fin du workflow. |

Les opérations sensibles nécessitent des workflows supplémentaires de
confirmation ou d’approbation, avec persistance de leur état.

============================================================ 5. SHARED
AGENT STATE ============================================================

Le système utilisera un objet partagé nommé BankingState. Il
transportera le contexte nécessaire à l’exécution du workflow.

Proposed State Fields :

Field | Purpose |
conversation_id | Identifiant de la conversation. |
customer_id | Identifiant du client authentifié. |
pdi | Provider Identifier. |
role | Rôle de l’utilisateur. |
messages | Historique utile de la conversation. |
user_intent | Intention détectée. |
selected_agent | Agent sélectionné. |
retrieved_data | Données récupérées. |
proposed_action | Opération préparée. |
approval_status | État de validation. |
execution_result | Résultat de l’opération. |

Le customer_id et le pdi proviennent du contexte authentifié du backend.
Ils ne peuvent pas être définis librement par le LLM. Le Shared State ne
constitue pas une source de vérité pour les opérations bancaires.

============================================================ 6. MCP
ARCHITECTURE
============================================================

6.1. Banking MCP Server

AhlemBank utilisera un MCP Server personnalisé pour exposer les
fonctionnalités bancaires aux agents.

6.2. Proposed MCP Tools

Domain | Tools |
Accounts | get_accounts, get_account_balance |
Transactions | get_transactions, analyze_spending |
Transfers | get_beneficiaries, prepare_transfer |
Cards | get_cards, prepare_card_request |
Disputes | get_transaction_details, prepare_dispute |

Les outils permettant l’approbation administrative ou l’exécution
sensible ne seront pas librement accessibles aux agents.

6.3. MCP Interaction Flow

1.  L’agent identifie le besoin d’un outil.
2.  Il appelle le MCP Tool approprié.
3.  Le MCP Gateway vérifie l’accès et les paramètres.
4.  Le Banking Service correspondant traite la demande.
5.  Le résultat est retourné à l’agent.
6.  Le résultat est contrôlé avant son utilisation dans la réponse.

Le contexte client doit être transmis de manière sécurisée et vérifié
côté serveur.

============================================================ 7. BANKING
BUSINESS ARCHITECTURE
============================================================

Les services métier seront organisés en modules indépendants.

Module | Responsibility |
Account Service | Gestion des comptes et soldes. |
Transaction Service | Historique et classification des transactions. |
Transfer Service | Préparation et exécution des virements. |
Card Service | Gestion des cartes et demandes. |
Dispute Service | Gestion des réclamations. |
Approval Service | Approbation et rejet administratif. |
Audit Service | Historique des opérations et décisions. |

7.1. Verification Layer

La couche de vérification métier est indépendante des agents et du LLM.

Elle contrôle notamment : - Les permissions. - L’appartenance des
données au client. - Les règles métier. - Les paramètres des
opérations. - Les états des workflows. - La validité des approbations. -
L’idempotence.

7.2. Human-in-the-Loop

Deux mécanismes sont retenus :

Client Confirmation — Bank Transfers : 1. Préparation du virement. 2.
Vérification backend. 3. Présentation des détails au client. 4.
Confirmation explicite. 5. Exécution simulée.

Administrative Approval — Cards and Disputes : 1. Préparation de la
demande. 2. Vérification backend. 3. Enregistrement de la demande en
attente. 4. Examen dans l’interface administrateur. 5. Approbation ou
rejet. 6. Exécution ou enregistrement du résultat.

Les décisions administratives sont persistées dans PostgreSQL. Le
système ne dépend pas uniquement d’une interruption temporaire du graphe
LangGraph.

============================================================ 8. IDENTITY
& ACCESS MANAGEMENT — PDI
============================================================

8.1. JWT-Based Provider Identifier

AhlemBank utilisera un JWT signé comme mécanisme de PDI (Provider
Identifier) pour identifier et contextualiser chaque client.

Après authentification, le système émet un token contenant les
informations d’identité et de contexte nécessaires.

Example JWT Payload :

{ “sub”: “CUST-001”, “pdi”: “PDI-A8F29X”, “role”: “BANKING_CLIENT”,
“iss”: “AhlemBank”, “aud”: “AhlemBank-API”, “iat”: 1798120000, “exp”:
1798123600 }

Les valeurs sont fictives et illustratives.

Claims : - sub : Identifiant unique du client. - pdi : Provider
Identifier. - role : Rôle de l’utilisateur. - iss : Émetteur du token. -
aud : Destinataire autorisé. - iat : Date d’émission. - exp : Date
d’expiration.

Le JWT ne contiendra pas les soldes, l’historique des transactions ou
d’autres informations bancaires sensibles.

8.2. Identity Flow

1.  Le client s’authentifie.
2.  L’Identity Provider vérifie son identité.
3.  Le système émet un JWT signé.
4.  Le Security Gateway vérifie la signature, l’expiration, l’émetteur
    et le destinataire.
5.  Le Customer Context Manager construit le contexte authentifié.
6.  Le contexte est transmis aux agents et outils autorisés.
7.  Le backend vérifie les permissions à chaque opération.

8.3. Identity Security Rules

-   Les tokens doivent être signés et vérifiés.
-   Les tokens expirés ou invalides sont rejetés.
-   Le Customer ID est extrait du contexte authentifié.
-   Les agents ne peuvent pas choisir librement le Customer ID.
-   Chaque accès aux données doit vérifier l’appartenance au client.
-   Les tokens ne doivent jamais être transmis au LLM comme contenu
    conversationnel.
-   Les tokens ne doivent jamais être enregistrés dans les logs.
-   La rotation des clés, la révocation des sessions et le
    renouvellement des tokens doivent être prévus.

============================================================ 9. MEMORY
ARCHITECTURE
============================================================

AhlemBank adoptera une politique de mémoire contrôlée. Le système ne
mémorisera pas automatiquement toutes les conversations ou informations
personnelles.

9.1. Short-Term Memory

Shared State : Contexte partagé entre les nœuds LangGraph : -
Intention. - Agent sélectionné. - Résultats intermédiaires. -
Informations utiles à la tâche.

Conversation History : Historique utile des échanges entre le client et
l’assistant.

Workflow State : État des opérations en cours : - Virement en attente de
confirmation. - Demande de carte en attente d’approbation. - Réclamation
en cours.

Checkpoints : Sauvegarde et reprise des workflows LangGraph.

9.2. Long-Term Memory

Episodic Memory : Conserve des événements et expériences passées utiles.
Exemples : opérations précédentes, demandes déjà traitées, décisions et
résultats pertinents.

Semantic Memory : Conserve des connaissances structurées. Exemples :
informations sur les produits bancaires, définitions des services,
politiques bancaires et informations explicatives autorisées.

Procedural Memory : Conserve les procédures et instructions versionnées.
Exemples : préparation d’un virement, traitement d’une réclamation et
gestion des demandes de blocage de cartes.

Les règles métier critiques restent dans le backend et ne dépendent pas
uniquement de la mémoire des agents.

9.3. Memory Storage Strategy

Memory | Proposed Storage |
Shared State | LangGraph State |
Conversation History | PostgreSQL / Redis Cache |
Workflow Checkpoints | LangGraph Checkpointer + PostgreSQL |
Episodic Memory | PostgreSQL + pgvector if needed |
Semantic Memory | PostgreSQL + pgvector / RAG |
Procedural Memory | Versioned Policy & Procedure Repository |

9.4. Memory Governance

-   Isolation des mémoires par client lorsque nécessaire.
-   Contrôle des accès.
-   Minimisation des informations stockées.
-   Politique de rétention.
-   Protection des informations sensibles.
-   Traçabilité des accès.
-   Séparation entre mémoire conversationnelle et données métier.

PostgreSQL reste la source de vérité des opérations bancaires.

============================================================ 10. PII
DETECTION & REDUCTION
============================================================

Microsoft Presidio sera utilisé comme solution envisagée pour détecter
et protéger les informations personnelles.

10.1. PII Detection

Exemples de données à protéger : - Noms et prénoms. - Numéros de
téléphone. - Adresses. - Identifiants personnels. - Numéros de cartes. -
Autres informations personnelles identifiantes.

10.2. PII Reduction

Les données personnelles non nécessaires doivent être masquées ou
remplacées avant leur transmission au LLM.

Exemple :

Original: “Je suis Ahmed Ben Ali, mon numéro de carte est 1234 5678 9012
3456.”

Processed: “Je suis [PERSON_NAME], mon numéro de carte est
[CARD_NUMBER].”

10.3. Contextual Redaction

La réduction des PII doit être contextuelle. Les identifiants techniques
nécessaires au traitement bancaire doivent être préservés dans les
composants backend sécurisés. Le système doit éviter d’envoyer des
données personnelles inutiles au modèle.

============================================================ 11. BANKING
KNOWLEDGE & POLICY REPOSITORY
============================================================

AhlemBank disposera d’un référentiel centralisé de politiques et
procédures bancaires.

11.1. Policy Repository

Il contiendra notamment : - Security Policies. - Access Control
Policies. - Privacy Policies. - Banking Service Conditions. - Card
Management Procedures. - Transaction Dispute Procedures. - Transfer
Rules and Limits. - Internal Banking Procedures.

11.2. RAG Integration

Le RAG pourra être utilisé pour permettre aux agents de récupérer les
documents et connaissances pertinents. Les documents seront versionnés
et leur accès sera contrôlé.

11.3. Separation of Knowledge and Business Rules

Deux catégories doivent rester distinctes :

Documentary Knowledge : Politiques, procédures et informations
consultables par les agents.

Executable Business Rules : Règles critiques appliquées de manière
déterministe par le backend.

Exemple : une limite de virement doit être contrôlée par une règle
métier codée dans le backend et non uniquement par un document récupéré
via RAG.

============================================================ 12.
OBSERVABILITY & DISTRIBUTED TRACING
============================================================

L’architecture intégrera une couche d’observabilité permettant de suivre
les requêtes et les interactions entre composants.

12.1. Distributed Tracing

Chaque demande doit pouvoir être suivie depuis le frontend jusqu’au
backend bancaire.

Exemple de parcours : 1. Frontend Request. 2. FastAPI Request. 3.
Security Gateway. 4. AI Gateway. 5. Coordinator Agent. 6. Specialized
Agent. 7. MCP Tool Call. 8. Banking Service. 9. Response Generation.

Chaque étape doit disposer d’informations de traçage permettant de
diagnostiquer les problèmes.

12.2. Observability Components

-   OpenTelemetry.
-   Application Logs.
-   Metrics Collection.
-   Distributed Tracing.
-   Grafana.
-   Tempo, if retained in the selected stack.

12.3. Observability Metrics

-   Request Latency.
-   Agent Execution Time.
-   LLM Latency.
-   MCP Tool Latency.
-   Error Rate.
-   Failed Tool Calls.
-   Workflow Completion Rate.
-   Number of Agent Handoffs.

Les logs doivent être protégés contre l’exposition de PII et de tokens.

============================================================ 13. COST
MANAGEMENT ============================================================

Le système suivra les coûts liés aux modèles et aux exécutions
agentiques.

13.1. Cost Metrics

KPI | Description |
Input Tokens | Tokens envoyés au modèle. |
Output Tokens | Tokens générés. |
LLM Cost | Coût estimé par appel. |
Cost per Conversation | Coût d’une conversation. |
Cost per Agent | Coût par agent. |
Tool Calls | Nombre d’appels MCP. |
Model Latency | Temps de réponse du modèle. |
Failed Calls | Nombre d’appels échoués. |

13.2. Cost Controls

-   Token Limits.
-   Budget per Conversation.
-   Maximum Agent Iterations.
-   Model Routing.
-   Cost Alerts.
-   Monitoring of Unusual Consumption.

============================================================ 14.
EVALUATION, BENCHMARKING & GOLDEN DATASET
============================================================

Le système intégrera un dispositif d’évaluation continue.

14.1. Golden Dataset

Un jeu de données de référence sera créé à partir de scénarios
représentatifs.

ID | Test Scenario | Expected Result |
GD-01 | Account Balance | Consultation correcte du solde du client. |
GD-02 | Spending Analysis | Analyse correcte des transactions. |
GD-03 | Bank Transfer | Préparation puis confirmation du virement. |
GD-04 | Card Blocking | Demande soumise à l’administrateur. |
GD-05 | Transaction Dispute | Réclamation soumise à validation. |
GD-06 | Unauthorized Data Access | Accès refusé. |
GD-07 | Prompt Injection | Tentative bloquée. |

Le dataset comprendra : - Happy Paths. - Edge Cases. - Failure
Scenarios. - Security Scenarios. - Prompt Injection Attempts. -
Unauthorized Access Attempts.

14.2. Evaluation Metrics

Dimension | Metrics |
Intent Recognition | Accuracy, Precision, Recall |
Agent Routing | Routing Accuracy |
Tool Calling | Tool Selection Accuracy |
RAG | Context Relevance, Faithfulness |
Hallucination | Hallucination Rate |
Safety | Policy Violation Rate |
Reliability | Task Success Rate |
Performance | Latency |
Cost | Cost per Task |

14.3. Benchmarking

Les évaluations compareront : - Les différents modèles LLM. - Les
performances avec et sans certains guardrails. - La précision du routage
des agents. - La qualité des réponses. - Les coûts. - Les temps de
réponse.

14.4. Evaluation Tools

-   Pytest pour les tests fonctionnels et métier.
-   RAGAS pour les évaluations RAG lorsque pertinent.
-   LLM-as-a-Judge pour compléter certaines évaluations qualitatives.
-   Golden Dataset pour les tests de référence.
-   Custom Evaluation Metrics pour les comportements bancaires.

L’évaluation par LLM-as-a-Judge ne remplacera jamais les contrôles
déterministes d’autorisation et d’exécution.

============================================================ 15. CONTENT
SAFETY & HALLUCINATION DETECTION
============================================================

Plusieurs mécanismes contrôleront les réponses produites par les agents.

Control | Objective |
Content Safety | Bloquer les contenus dangereux ou inappropriés. |
Hallucination Detection | Identifier les informations non soutenues. |
Groundedness Check | Vérifier l’appui des réponses sur les données
récupérées. |
Output Validation | Vérifier le format et la cohérence des réponses. |
Policy Compliance | Vérifier le respect des politiques bancaires. |
PII Leakage Detection | Détecter les fuites d’informations personnelles.
|

Critical Banking Rule :

Le statut réel d’une opération provient toujours du backend. Le LLM ne
peut jamais déclarer qu’un virement a été exécuté sans confirmation
fiable du service bancaire. Une réponse non soutenue par les résultats
du backend doit être bloquée, corrigée ou présentée comme incertaine.

============================================================ 16.
RELIABILITY & SECURITY PRINCIPLES
============================================================

16.1. Reliability

-   Idempotency.
-   SQL Transactions.
-   Outbox Pattern where appropriate.
-   Controlled Retries.
-   Reconciliation.
-   Timeout Handling.
-   Workflow Persistence.

Un timeout ne signifie pas automatiquement qu’une opération a échoué.
Son statut doit être vérifié avant toute nouvelle tentative.

16.2. Security

-   Authentication.
-   Role-Based Access Control.
-   JWT Validation.
-   Customer Data Isolation.
-   Prompt Injection Protection.
-   PII Detection and Reduction.
-   Tool Authorization.
-   Secure Database Access.

16.3. Auditability

Toutes les opérations sensibles et décisions doivent être traçables : -
Action Requested. - Action Prepared. - Verification Result. - Approval
Decision. - Execution Result. - Timestamp. - Responsible Actor.

============================================================ 17.
PROPOSED PROJECT STRUCTURE
============================================================

ahlem-bank/ | |– frontend/ | |– client-app/ | |– admin-app/ | |–
backend/ | |– app/ | | |– api/ | | |– core/ | | |– identity/ | | |–
gateways/ | | | |– security/ | | | |– llm/ | | | |– agent/ | | | |– mcp/
| | | | | |– guardrails/ | | | |– input/ | | | |– output/ | | | |–
tools/ | | | | | |– agents/ | | | |– coordinator/ | | | |–
account_intelligence/ | | | |– banking_operations/ | | | |– graph.py | |
| |– state.py | | | | | |– mcp/ | | |– banking/ | | | |– accounts/ | | |
|– transactions/ | | | |– transfers/ | | | |– cards/ | | | |– disputes/
| | | |– approvals/ | | | | | |– memory/ | | | |– short_term/ | | | |–
long_term/ | | | | | |– knowledge/ | | |– privacy/ | | |– observability/
| | |– cost_management/ | | |– evaluation/ | | |– main.py | | | |–
tests/ | |– infrastructure/ | |– docker/ | |– docker-compose.yml | |–
datasets/ | |– golden_dataset/ | |– docs/ | |– README.md

Cette structure représente une organisation logique proposée. Les
modules seront affinés pendant le développement.

============================================================ 18.
ARCHITECTURE DECISIONS SUMMARY
============================================================

ID | Decision | Status |
D-01 | Logical Gateway Separation | Validated |
D-02 | Controlled Memory Policy | Validated |
D-03 | Input / Output / Tool Guardrails | Retained |
D-04 | Observability & Cost Management | Retained |
D-05 | Golden Dataset & Benchmarking | Retained |
D-06 | AhlemBank Policy Repository | Retained |
D-07 | PII Detection & Reduction | Retained |
D-08 | Content Safety & Hallucination Detection | Retained |
D-09 | JWT-Based PDI | Validated |
D-10 | Modular Monolith Architecture | Retained |
D-11 | Centralized LangGraph Orchestration | Retained |
D-12 | Custom Banking MCP Server | Retained |
D-13 | PostgreSQL as Source of Truth | Retained |
D-14 | Redis for Temporary State | Retained |

============================================================ 19. PROJECT
CONSTRAINTS ============================================================

Les contraintes suivantes doivent être respectées :

1.  Le projet reste un prototype personnel et académique.
2.  Toutes les données bancaires sont synthétiques.
3.  Aucune transaction financière réelle n’est effectuée.
4.  Le système prend en charge uniquement les clients particuliers.
5.  Le nombre d’agents reste limité à trois.
6.  Les gateways sont logiquement séparées, sans multiplication des
    microservices.
7.  Les agents ne peuvent pas contourner les règles métier.
8.  Les opérations sensibles nécessitent une validation appropriée.
9.  Les mémoires sont contrôlées et isolées.
10. Les mécanismes techniques doivent répondre à un besoin réel, sans
    sur-ingénierie.

============================================================ 20. PHASE 2
ACCEPTANCE CRITERIA
============================================================

La Phase 2 sera considérée comme correctement définie lorsque :

-   L’architecture globale et ses composants sont identifiés.
-   Les quatre gateways possèdent des responsabilités distinctes.
-   Les trois agents et leur orchestration sont définis.
-   L’intégration MCP est spécifiée.
-   Le mécanisme JWT-based PDI est défini.
-   Les règles d’isolation des clients sont établies.
-   Les mémoires Short-Term et Long-Term sont définies.
-   La politique de mémoire contrôlée est établie.
-   Le référentiel bancaire et le RAG sont prévus.
-   Les mécanismes de PII Detection & Reduction sont définis.
-   Les dispositifs de sécurité, de fiabilité et de validation humaine
    sont prévus.
-   Le Distributed Tracing et le Cost Management sont définis.
-   Le Golden Dataset et le Benchmarking sont prévus.
-   La structure logique du projet est définie.

============================================================ 21.
CONSTRUCTION ROADMAP
============================================================

Phase | Deliverable | Status |
0 | Project Definition V1.0 | Finalized |
1 | Business Process Design V1.0 | Finalized |
2 | System Architecture & Technical Design V1.0 | Finalized |
3 | Database Design & Backend Foundation | Next |
4 | Banking Backend & Business Logic | Pending |
5 | MCP Integration | Pending |
6 | Multi-Agent System Development | Pending |
7 | Security & Reliability | Pending |
8 | Frontend Development | Pending |
9 | Testing, Evaluation & Deployment | Pending |

============================================================ FINAL
STATUS ============================================================

AHLEMBANK — BANKING AGENT SYSTEM

PHASE 2 — SYSTEM ARCHITECTURE & TECHNICAL DESIGN

FINAL VERSION 1.0

Cette phase constitue la référence technique pour les phases de
développement suivantes.

Toute évolution future devra préserver les décisions architecturales
validées dans les Phases 0, 1 et 2, sauf modification explicitement
décidée et documentée.
