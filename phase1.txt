AHLEMBANK
BANKING AGENT SYSTEM
PHASE 1 — BUSINESS PROCESS DESIGN
FINAL VERSION 1.0
Validated

1. Business Context
AhlemBank est une banque fictive proposant un assistant bancaire conversationnel basé sur une architecture multi-agents.

Le système permet aux clients particuliers d'interagir avec leurs services bancaires en langage naturel afin de consulter leurs comptes, analyser leurs dépenses et demander des opérations bancaires.

Les opérations sensibles sont soumises à des mécanismes de vérification et de validation humaine.

Le système utilise exclusivement des données synthétiques et un environnement bancaire simulé.
2. Actors Identification
ID	Acteur	Responsabilité
A01	Banking Client	Consulte ses données et demande des opérations.
A02	Banking Administrator	Examine, approuve ou rejette les demandes sensibles.
A03	System Administrator	Gère les utilisateurs, rôles et paramètres techniques.
A04	Multi-Agent System	Comprend, analyse et prépare les demandes.
3. Functional Scope
Six groupes fonctionnels sont retenus.
ID	Fonctionnalité	Description
F01	Authentication & Access	Authentification et contrôle des accès.
F02	Account Consultation	Consultation des comptes et soldes.
F03	Transaction Intelligence	Consultation et analyse des transactions.
F04	Bank Transfer Management	Préparation, confirmation et exécution des virements.
F05	Card Management	Demandes de blocage et déblocage des cartes.
F06	Transaction Dispute Management	Signalement et traitement des réclamations.
4. Actors and Responsibilities
Banking Client
- Consulter ses comptes et soldes.
- Consulter ses transactions.
- Demander une analyse de ses dépenses.
- Demander un virement.
- Confirmer ou annuler un virement.
- Demander le blocage ou déblocage d'une carte.
- Signaler une transaction contestée.
- Consulter le statut de ses demandes.
Banking Administrator
- Consulter les demandes en attente.
- Examiner les demandes de gestion de cartes.
- Examiner les réclamations.
- Approuver ou rejeter les demandes.
- Consulter l'historique des décisions.
System Administrator
- Gérer les utilisateurs et leurs rôles.
- Configurer les paramètres techniques.
- Administrer le système.
Multi-Agent System
- Comprendre les demandes.
- Orchestrer les tâches.
- Consulter et analyser les informations bancaires.
- Préparer les opérations.
- Communiquer les résultats au client.
5. Multi-Agent Responsibilities
Le système comporte exactement trois agents.
Agent	Responsabilités
Coordinator Agent	Compréhension, routage, orchestration et synthèse des résultats.
Account Intelligence Agent	Comptes, soldes, transactions et analyse des dépenses.
Banking Operations Agent	Préparation des virements, demandes de cartes et réclamations.
Les agents ne disposent pas du pouvoir d'autoriser ou d'exécuter directement les opérations sensibles.

L'autorisation relève du backend et des acteurs humains habilités.
6. Business Processes
Cinq processus métier sont définis :
- BP01 — Account Consultation : consultation des comptes et soldes.
- BP02 — Transaction Analysis : consultation et analyse des dépenses.
- BP03 — Bank Transfer : préparation, confirmation et exécution simulée d'un virement.
- BP04 — Card Management : préparation et approbation administrative des demandes de blocage et déblocage.
- BP05 — Transaction Dispute : préparation et approbation administrative des réclamations.
Approval Workflows
Bank Transfer
1. Préparation par l'agent.
2. Vérification backend.
3. Confirmation du client.
4. Exécution simulée.
Card Management
1. Préparation par l'agent.
2. Vérification backend.
3. Approbation administrative.
4. Exécution simulée.
Transaction Dispute
1. Préparation de la réclamation.
2. Vérification backend.
3. Approbation administrative.
4. Enregistrement de la réclamation.

7. Operational Lifecycles
Opération	États principaux
Transfer	DRAFT → PENDING_CLIENT_CONFIRMATION → CONFIRMED → EXECUTED
Card Request	REQUESTED → PENDING_ADMIN_APPROVAL → APPROVED → EXECUTED
Dispute	DRAFT → PENDING_ADMIN_APPROVAL → APPROVED → REGISTERED
États alternatifs prévus : REJECTED, CANCELLED et FAILED. Le virement peut également expirer avant confirmation.

L'état de la carte est indépendant de celui de sa demande : ACTIVE ou BLOCKED.
8. Business Rules
ID	Règle métier
BR-01	Seuls les clients particuliers sont pris en charge.
BR-02	Un client accède uniquement à ses propres données bancaires.
BR-03	Toute action est soumise à une vérification des permissions.
BR-04	Les agents préparent les opérations, mais ne les autorisent pas.
BR-05	Un virement nécessite une confirmation explicite du client.
BR-06	Toute modification du virement invalide la confirmation précédente.
BR-07	Le blocage et le déblocage des cartes nécessitent une approbation administrative.
BR-08	Les réclamations nécessitent une approbation administrative avant leur enregistrement.
BR-09	Le backend exécute uniquement les opérations autorisées.
BR-10	Une opération ne doit pas être exécutée deux fois accidentellement.
BR-11	Toute opération et décision doit être traçable.
BR-12	Toutes les opérations sont simulées.
9. Functional Requirements
ID	Exigence
FR-01	Authentifier les clients.
FR-02	Contrôler les permissions d'accès.
FR-03	Consulter les comptes et soldes.
FR-04	Consulter les transactions.
FR-05	Analyser les dépenses.
FR-06	Comprendre les demandes en langage naturel.
FR-07	Orchestrer les demandes via le Coordinator Agent.
FR-08	Traiter les consultations via l'Account Intelligence Agent.
FR-09	Préparer les opérations via le Banking Operations Agent.
FR-10	Préparer les virements.
FR-11	Demander la confirmation du client avant leur exécution.
FR-12	Préparer les demandes de blocage et déblocage de cartes.
FR-13	Soumettre les demandes de cartes à l'administrateur.
FR-14	Préparer les réclamations.
FR-15	Soumettre les réclamations à l'administrateur.
FR-16	Permettre à l'administrateur d'approuver ou de rejeter les demandes.
FR-17	Exécuter les opérations autorisées via le backend.
FR-18	Enregistrer les opérations et leurs résultats.
FR-19	Prévenir les doubles exécutions.
FR-20	Permettre le suivi du statut des demandes.
10. Non-Functional Requirements
ID	Catégorie	Exigence
NFR-01	Security	Protection des données bancaires.
NFR-02	Authorization	Contrôle des accès côté backend.
NFR-03	Reliability	Gestion des erreurs et interruptions.
NFR-04	Idempotency	Prévention des doubles exécutions.
NFR-05	Traceability	Historique des actions et décisions.
NFR-06	Maintainability	Architecture modulaire.
NFR-07	Performance	Temps de réponse raisonnable.
NFR-08	Cost Control	Maîtrise des appels LLM et ressources.
NFR-09	Human Control	Validation humaine des opérations sensibles.
11. User Interfaces
Trois espaces fonctionnels sont prévus.
Client Interface

Interface conversationnelle

Consultation bancaire, analyse des dépenses, demandes de virements, gestion des cartes et réclamations.


Banking Administrator Interface

Interface dédiée aux approbations

Liste des demandes en attente, consultation des détails, approbation, rejet et historique des décisions.


System Administrator Interface

Administration technique

Gestion des utilisateurs, rôles et paramètres du système.



12. Project Constraints
- Application destinée aux clients particuliers uniquement.
- Données bancaires synthétiques.
- Aucune connexion à une banque réelle.
- Aucune transaction financière réelle.
- Trois agents exactement.
- Validation humaine pour les opérations sensibles.
- Architecture modulaire sans sur-ingénierie.
13. Acceptance Criteria
La Phase 1 sera considérée comme correctement implémentée lorsque le système permettra :
1. De consulter les comptes et soldes d'un client.
2. D'analyser ses transactions.
3. De préparer et exécuter un virement après confirmation.
4. De soumettre les demandes de cartes à un administrateur.
5. De soumettre les réclamations à un administrateur.
6. De gérer les approbations et rejets depuis une interface dédiée.
7. De garantir la vérification des permissions et la traçabilité des opérations.