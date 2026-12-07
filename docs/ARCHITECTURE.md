# Architecture du produit Forest 0.2

Un seul contrôleur orchestre chaque campagne. L'application prépare un contrat
et transporte une copie figée du même paquet sur ROMEO. Les expériences
archivées ne sont pas incluses dans la wheel.

| Domaine | Modules | Frontière |
|---|---|---|
| Recherche | `search/` | Une proposition TreeQuest par admission ; seuls les résultats mesurés passent à `tell` |
| Orchestration | `controller.py`, `forest_scheduler.py`, `active_scheduler.py`, `research_nodes.py`, `completion.py`, `integration_policy.py`, `integration_contract.py` | Concurrence des générations, drainage, intégration et confirmation |
| Contrôle scientifique | `active_*.py`, dont `active_forest.py` et `active_settings.py` ; `mother*.py`, dont `mother_contract.py` | Décisions versionnées ; analyses et citations distinguées des mesures |
| Configuration | `config.py`, `config_schema.py` | Valeurs par défaut et validation dans l'ordre historique ; le premier écart donne le message |
| Évaluation | `evaluator.py`, `toolchain.py`, `submission.py` | Compilation, correction, mesure et exécutable exact |
| Preuves | `registry.py`, `memory/`, `evolution_archive.py`, `reporting.py`, `final_report.py` | Registre transactionnel ; mémoire issue de ce registre ; rapports ; gabarit du rapport de fin, rempli sans modèle |
| Socle | `core.py`, `support/` | Erreurs, empreintes et identifiants ; petites opérations partagées par les autres modules |
| I/O durable | `storage/`, verrou OS de `core.py` | Publication atomique, sauvegarde SQLite et restauration vérifiée |
| Modèles | `codex_*.py`, `mailbox_wire.py`, `model_*.py`, `request_pool.py`, `ollama_backend.py`, `proposal_contract.py`, `source_request.py`, `backends.py` | Identité figée, requêtes et reçus ; aucune attribution de score par le modèle |
| Application | `webapp/api.py`, `webapp/routes/`, `projects.py`, `store.py`, `campaigns.py`, `webapp/static/` | API locale, import comme données, consultation sans pickle ; interface qui échappe par défaut |
| ROMEO | `webapp/execution.py`, `remote_runner.py`, `runner_support.py`, `project_protocol.py`, et `app_authorization.py` à la racine du paquet | Plan et soumission explicites, exécution autonome, collecte |

- **Ordonnanceurs.** `research_nodes.py` porte les étapes communes aux deux
  ordonnanceurs. Un nœud est généré sur un thread de travail. La vague initiale
  de N arbres est admise et préparée d'un bloc, puis son envoi est enregistré ;
  si la préparation d'un de ses arbres échoue, la vague entière est abandonnée
  et l'erreur remonte. Hors de cette vague, l'échec de la préparation d'un nœud
  règle son essai admis ou compte une panne d'infrastructure.
- **Intégration.** `completion.py` exécute aussi la boucle d'assemblage guidée
  par la mémoire (`integrate_memory`, auparavant dans `integration_policy.py`).
  `integration_policy.py` garde les tours bornés de lecture et de sélection de
  Mother ; `integration_contract.py` porte leurs bornes, leur prompt et leur
  validateur.
- **Mode actif et Mother.** `active_settings.py`, feuille du graphe d'import,
  porte l'identité, les valeurs par défaut et les réglages du mode actif.
  `mother_contract.py` porte les schémas de plan, le prompt de planification,
  le validateur de plan et leur limite de texte ; `mother.py` garde les anciens
  noms.
- **Forêt active.** Côté moteur, seul `active_forest.py` construit la clé
  `active_forest:{epoch}`, sérialise l'enregistrement en JSON et le lit ou
  l'écrit par une requête qui le vise ; `observer_snapshot` relit toutes les
  métadonnées sans interpréter celle-ci. `active_forest.py` porte aussi la
  valeur par défaut, les accesseurs de lecture et les `TypedDict` qui
  documentent la forme stockée, anciens enregistrements compris. `save` écrit
  l'enregistrement et ses événements dans une même transaction. Les transitions
  restent des modifications en place du dictionnaire dans `active_state`
  (décisions de Mother), `active_lifecycle` (cycle de vie de la clôture et des
  progrès) et `active_control` (tâches de contrôle, entrées des analystes,
  marqueurs de Mother). Seuls les tests de `tests/test_active_forest.py`
  vérifient ces `TypedDict` ; la CI ne lance aucun contrôle de types. La vue des
  campagnes de l'application lit la ligne avec sa propre requête tolérante.
- **Configuration.** `config.py` porte les valeurs par défaut, celles des
  anciens profils finis et `validate`, une suite ordonnée d'étapes.
  `config_schema.py` exprime les contraintes par champ en parties de schéma
  Draft 2020-12 ; chaque nœud qui peut échouer porte le message historique dans
  `x-message`, et une clé requise absente donne celui de sa propriété. Son
  propre validateur les applique strictement : `integer` désigne exactement un
  `int`, `number` un `int` ou un `float` mais jamais un booléen, et le format
  `finite` refuse NaN, les infinis et les entiers trop grands pour un flottant.
  Ces parties ne forment donc pas un schéma portable ; `jsonschema` est importé
  à la première validation. Les règles entre champs restent des étapes de
  `config.py`, sauf les conditions `if` qu'une partie applique à la place
  historique de leur message, comme les rôles A/B/C de la démonstration recette
  ou les cycles finis de l'énumération. Les validateurs délégués restent dans
  leurs modules : `forest`, `active_contract`, `memory.contract`,
  `search.policy`, `evolution_archive`, `diagnostics_contract`,
  `execution_validation`, `submission`, `adaptive_budget`, `model_skills`,
  `model_policy`, `ollama_backend` et `compatibility`. Le premier écart détecté
  lève `ForestError` avec son message, par exemple « protocol must be an
  object » quand `protocol` n'est pas un objet ; la CLI affiche alors
  `hpc-forest: ...` et sort avec le code 2. Une section `budget`, `completion`,
  `schedule`, `forest` ou `ollama` qui n'est pas un objet peut encore échouer
  avant son contrôle, avec `AttributeError` ou `TypeError`.
- **Évaluation.** `evaluator.py` contient aussi `ProjectEvaluator`, l'exécuteur
  protégé des projets importés, auparavant dans `webapp/runner_support.py`, qui
  le réexporte.
- **Socle et stockage.** `core.py` porte les erreurs, les empreintes, le verrou
  de fichier, les processus bornés, les missions et les identifiants
  d'expérience. `support/` regroupe les prédicats numériques et les listes
  d'identifiants de preuve, les budgets et les noms de politique, les versions
  de protocole, les redirections HTTP jamais suivies, les instantanés de sources
  bornés, les gains médians avec leur borne bootstrap et les cellules CSV
  inertes. `storage/sqlite.py` fournit `transaction`, une unité de travail
  SQLite qui s'applique entière ou s'annule, puis ferme toujours la connexion
  (magasins de l'application et de la documentation). `storage/files.py`
  détecte aussi les liens symboliques et les jonctions Windows (`is_link`) et
  rend la forme simple d'un chemin Windows étendu (`plain_text`).
- **Modèles.** `mailbox_wire.py` fixe le nom du protocole de la messagerie
  Codex, les octets JSON canoniques et leur SHA-256, avec la seule bibliothèque
  standard. `proposal_contract.py` valide le schéma et les fichiers d'une
  proposition de sources ; `source_request.py` l'applique (`apply_proposal`)
  pour la messagerie Codex comme pour Ollama. `backends.py` partage les valeurs
  des résultats jamais commencés.
- **Application.** `webapp/api.py` contient la fabrique `create_app` : elle
  construit les services, ajoute l'intergiciel `LocalBoundary` (Host, Origin,
  en-tête `X-Forest-Request`, taille des requêtes), convertit les erreurs
  (`AppError` en 400, `NotFound` en 404, `OSError` en 503 avec un message
  neutre) et sert les fichiers statiques. Les points d'accès sont dans
  `webapp/routes/`, une fabrique `APIRouter` par ressource : `info`, `projects`,
  `missions`, `campaigns` et `history`. Cet ordre d'inclusion fixe l'ordre de
  correspondance des routes et celui de `/openapi.json`. Dans `webapp/static/`,
  le gabarit `` html`…` `` échappe chaque valeur interpolée, `render()` est la
  seule insertion de HTML et `trusted()` n'apparaît qu'aux emplacements que
  liste `tests/test_web_html.mjs`.
- **Rapport de fin.** `final_report.py`, module pur du socle, porte le gabarit
  fixe du rapport de fin de campagne. `fill` recopie dans des sections au
  libellé figé les mesures, les décomptes, les durées et les identifiants
  enregistrés ; `markdown` rend le gabarit rempli. Aucun modèle n'est appelé.
  Le seul texte de modèle est cité tel que la campagne l'a enregistré (sujets
  des arbres, proposition de la version retenue), borné et neutralisé pour
  Markdown. `reporting.report` remplit le gabarit depuis le registre et écrit
  `report/rapport.md`. `webapp/campaigns.py` le remplit depuis sa copie en
  lecture seule, à chaque demande, pour la carte « Rapport de fin » de la page
  de résultat et pour le téléchargement : l'application ne sert pas le fichier
  du dossier de campagne. Les deux lecteurs partagent `outcome` (état affiché
  et temps confirmés), `research_trees` (arbres dans l'ordre d'affichage) et la
  requête `registry.COSTS` (décompte des tokens). `final-report.mjs` dispose les
  blocs reçus sans rien calculer ni formuler.
- **ROMEO.** `app_authorization.py` permet au worker natif de vérifier
  l'autorisation d'une mission de l'application contre son `launch.json` figé.
  Ce module du socle sert à `codex_process.py` : le cœur n'importe plus la
  couche web. `runner_support.py` ne fait plus que la préparation figée et
  l'empaquetage des résultats.

L'API `hpc_forest.search.Search` et les points d'entrée CLI sont conservés.
Les modules internes `memory_*`, `search_policy`, `search_baselines`,
`search_diagnostics` et `binary_search` ont été regroupés ; les outils et tests
suivent les nouveaux chemins. Les reproductions historiques utilisent leur
révision figée. Les autres fichiers conservent leurs noms pour limiter les
changements sans valeur fonctionnelle.

La refonte de maintenance postérieure à la 0.2.0 n'a renommé aucun fichier :
elle a créé des modules et déplacé des définitions. Un nom déplacé reste
importable depuis son ancien module, qui l'importe pour son propre usage ou le
réexporte explicitement (`from .x import nom as nom`) : `mother` vers
`mother_contract`, `integration_policy` vers `integration_contract`,
`active_state` et `active_lifecycle` vers `active_forest`, `active_contract`
vers `active_settings`, `ollama_backend` vers `proposal_contract`,
`codex_mailbox` vers `mailbox_wire`, `backends.ROLE_PURPOSE` vers `forest`,
`webapp.runner_support` vers `evaluator.ProjectEvaluator` et
`app_authorization.validate_authorization`, `memory.retrieval.text_digest` vers
`core`. Seule exception parmi les noms publics :
`integration_policy.integrate_memory` devient `completion.integrate_memory`, car
une réexportation fermerait un cycle d'import ; quelques noms privés sont aussi
remplacés. La [migration](MIGRATION-0.2.md#imports-internes) détaille ces
chemins.

Les parents de recherche et de délégation et les sources d'intégration restent
distincts. Un échec d'infrastructure ne porte pas de score ; un programme
incorrect reçoit zéro. Une combinaison est évaluée comme nouveau programme.
Les validations importées ne sont pas modifiées pour accepter un candidat.
Les réserves finales et la confirmation restent des phases séparées.

Une campagne fige cible, compilateur, protocole, dépendances, code contrôleur
et modèle. Une reprise vérifie ces identités. Les anciennes clés du conseiller
sont refusées à l'exécution ; `compatibility.py` ne contient que refus, copie
explicite et lecture historique.

## Dépendances internes

`tests/test_import_graph.py` reconstruit le graphe d'import depuis les sources
du paquet et vérifie les règles suivantes.

- **Aucun cycle.** Les imports de module, les imports dans une fonction et
  l'initialisation des paquets parents comptent tous : un import différé ne
  casse pas un cycle. Pour en casser un, descendre d'une couche le petit
  morceau pur qui le ferme, ou le passer en paramètre.
- **Couches.** `LEVELS` range chaque module dans une couche du tableau
  ci-dessous. Un module n'importe que sa couche ou une couche inférieure. Un
  nouveau module y est inscrit au moins au niveau du plus haut module qu'il
  importe, et au plus au niveau de chaque module qui l'importe.
- **Recherche.** Les couches 0 à 4 n'importent pas `hpc_forest.search` : son
  `__init__` charge le registre, numpy et TreeQuest.
- **Couche web.** Hors de `hpc_forest.webapp`, le code n'importe que le paquet
  `webapp`, qui ne contient qu'une docstring, et `webapp.project_protocol`,
  script de la bibliothèque standard copié à côté des projets figés. Les deux
  sont en couche 0.
- **Imports différés.** Chaque import interne placé dans une fonction figure
  dans `ALLOWED_LAZY` avec une raison d'une ligne. Les raisons admises sont un
  point d'entrée, un rôle de processus ou une sous-commande ; une pile Mother,
  Codex, de contrôle actif ou guidée par la mémoire tenue hors de
  `import hpc_forest.cli` ; des modules tenus hors de
  `import hpc_forest.config`, mesurés dans un interpréteur neuf. Un autre
  import se place au niveau du module, de même qu'un import d'un module que le
  module importateur charge déjà, sauf s'il lit à l'appel un nom de
  `CALL_TIME`, comme `pilot.prepare_suite` dans `cli._reliability_plan`. Le
  test exige l'entrée et sa raison d'une ligne ; le reste se vérifie en revue.
- **Noms remplacés à l'exécution.** Les tests et les scripts d'expérience
  remplacent les noms de `CALL_TIME` sur leur module. Les autres modules les
  lisent à l'appel : `from . import m` puis `m.nom(...)`, ou un import dans la
  fonction appelante, jamais `from m import nom` au niveau du module.
- **Démarrages légers.** Dans un interpréteur neuf, `import hpc_forest.cli` ne
  charge ni Mother, ni Codex, ni le contrôle actif, ni l'intégration guidée par
  la mémoire, ni l'observateur, ni la récupération de documentation ; `config`
  et `maintenance` ne chargent ni `hpc_forest.search`, ni numpy, ni TreeQuest ;
  `tree_observer` ne charge ni le contrôleur ni la recherche.
- **Une seule définition.** Des tests d'identité vérifient que les consommateurs
  d'une règle consolidée utilisent sa définition unique ;
  `test_consolidated_rules_keep_one_spelling` refuse une copie réécrite.

| Couche | Contenu | Exemples |
|---|---|---|
| 0 | Socle : cœur, stockage, support, identité et exécution des modèles, formats d'échange, documentation, collecteurs de diagnostic, gabarit du rapport de fin | `core`, `storage/`, `support/`, `model_policy`, `mailbox_wire`, `proposal_contract`, `app_authorization`, `final_report` |
| 1 | Réglages du mode actif, enregistrement de la forêt active, réglages de la forêt et de la mémoire | `active_settings`, `active_forest`, `forest`, `memory.contract` |
| 2 | Contrats : schémas, prompts et validateurs, sans registre ni backend | `active_contract`, `mother_contract`, `integration_contract`, `observer_contract` |
| 3 | Budgets et machine d'état de la forêt active ; le registre arrive en paramètre | `active_state`, `active_lifecycle`, `independent_budget`, `adaptive_budget` |
| 4 | Registre | `registry` |
| 5 | Services du registre | `search/`, `memory.store`, `memory.retrieval`, `observations`, `diagnostics` |
| 6 | Évaluation et génération | `evaluator`, `backends`, `codex_mailbox`, `node_harness`, `source_request` |
| 7 | Configuration | `config`, `config_schema` |
| 8 | Orchestration | `forest_scheduler`, `active_scheduler`, `research_nodes`, `completion`, `mother` |
| 9 | Racine de composition | `controller` |
| 10 | Interfaces | `cli`, `maintenance`, `reporting`, `webapp.api`, `webapp.routes.*` |

## Protocole d'évaluation 2

Les nouvelles campagnes figent `protocol.version = 2` ; une configuration figée
sans version garde le protocole 1, y compris à la reprise.

- **Faute ou panne.** Le binaire est compilé depuis un export exact du commit et
  s'exécute hors du worktree. Un délai dépassé, une écriture dans les sources, un
  exécutable modifié ou un code de sortie du candidat reçoivent 0. Seul
  l'outillage (runner, sonde, stockage) produit le code 70 et un score absent.
- **Disjoncteur.** La recherche s'arrête après `budget.infrastructure_breaker`
  pannes consécutives (3 par défaut). En confirmation, une panne n'écarte que le
  finaliste concerné ; sans référence, la confirmation est réessayée.
- **Mesures vérifiées.** Chaque exécution chronométrée est comparée à la sortie
  stable de la référence, avec une tolérance numérique de 1e-9, ou au
  vérificateur `protocol.benchmark_verify` lorsqu'il est configuré
  (`contract_tool.py verify` pour un contrat à tolérances). Une référence instable
  est enregistrée comme non vérifiable, jamais supposée correcte.
- **Statistique.** Les décisions utilisent la médiane. Après la confirmation, le
  vainqueur et la référence sont remesurés en série entrelacée neuve ; la
  promotion exige une borne basse bootstrap à 95 % du gain au moins égale à
  `minimum_gain`. La série et sa décision sont durables.
- **Remesure en recherche.** Trois échantillons trient chaque candidat. Si sa
  médiane annonce un gain d'au moins `minimum_gain` sur la référence de
  l'époque, il reçoit `protocol.search_remeasure` échantillons neufs (3 par
  défaut, 0 la désactive), chacun alterné avec un échantillon de la référence
  inchangée, compilée une fois par époque. Sa récompense d'arbre vient de ces
  échantillons neufs seuls, rapportés à la médiane de la référence du même
  créneau. Le tri a choisi le candidat sur ses premiers échantillons : les
  réutiliser ferait remonter un gain chanceux dans AB-MCTS, qui ne modélise pas
  le bruit de mesure. Le champ `search_remeasure` du résultat garde le tri, la
  série, le gain, ses bornes bootstrap à 95 % et la dérive de la référence. Une
  exécution ratée du candidat vaut 0, une exécution ratée de la référence est
  une panne. Une configuration figée sans `search_remeasure` n'en fait aucune.
- **Charges réservées.** `protocol.holdout_benchmarks` liste jusqu'à 4
  commandes de mesure qu'aucun échantillon de recherche n'utilise, par exemple
  une autre taille d'entrée. La remesure finale les chronomètre aussi, en série
  entrelacée, et compare leurs sorties à celles de la référence. Un vainqueur
  qui échoue sur une charge réservée, ou dont la borne haute du gain y est
  négative (ralentissement significatif), n'est pas promu. Une charge coupée
  par l'échéance ne décide rien.
- **Référence optimisée.** `protocol.tuned_reference_build` compile la
  référence inchangée avec une autre commande, par exemple de meilleures
  options de compilation. La remesure finale l'entrelace avec la référence et
  le vainqueur et enregistre, sous `tuned_reference`, son propre gain et celui
  du vainqueur contre elle. La promotion n'en dépend pas.
- **Calme.** Les compilations de développement attendent le verrou de la cible :
  aucune ne tourne pendant une mesure.
- **Confirmation cachée.** Les graines de confirmation du vérificateur par défaut
  sont tirées au moment de chaque confirmation ; un contrat ne stocke plus les
  sorties attendues de confirmation, recalculées par la référence protégée.

## Garde anti-triche

Les autres gardes protègent des fichiers. `source_guard.py` lit ce que fait le
programme candidat. Les nouvelles campagnes le figent dans `source_guard` ; une
configuration figée sans cette clé garde son évaluation historique.

- **Règles sur les sources.** Avant toute compilation, l'évaluateur lit les
  fichiers C, C++ et CUDA de `src/`, commentaires et chaînes neutralisés. Une
  règle ne s'applique qu'à une capacité absente du programme importé (commit
  racine du dépôt de campagne) : l'original n'est jamais rejeté pour son propre
  code, et la référence n'est jamais jugée. Règles toujours actives :
  `process-control` (fork, system, popen, exec), `network`, `raw-syscall`,
  `evaluator-probe` (variables `FOREST_*`, fichiers protégés, `getppid`) et
  `cross-run-state` (écriture de fichiers, mémoire partagée, `/tmp`, `/dev/shm`) :
  une exécution pourrait stocker un résultat relu par la suivante.
- **Streams CUDA.** Un stream créé par le candidat doit être synchronisé avant
  la fin du programme (`cuda-stream-sync`, désactivable par `cuda_streams`).
- **Contrat de la tâche.** `restrictions` active des interdits écrits dans le
  contrat : `filesystem_inspection`, `environment_inspection`,
  `process_inspection`, `timing_inspection`. `rules` ajoute des règles
  `{id, pattern, reason, scope}` converties des cas rencontrés. Avec les quatre
  restrictions du contrat blind-generalization, le garde rejette la sortie
  produit creux R2 (`fstat`, ligne 42, et `_fstat64`, ligne 29) et accepte les
  neuf autres sorties livrées, comme la revue manuelle.
- **Plancher physique.** `floor_seconds`, ou `roofline` (`flops`/`peak_flops`,
  `bytes`/`peak_bytes_per_second`), fixe le temps minimal d'une exécution
  chronométrée. Une exécution plus rapide est une violation. Une référence plus
  rapide que ce plancher arrête la campagne : le plancher est faux.
- **Mémoire de pointe.** Le premier échauffement, jamais chronométré, mesure la
  mémoire résidente maximale (`wait4`, Linux). Le candidat est rejeté au-delà de
  `memory_ratio` fois l'original plus `memory_slack_mib` (4 et 64 Mio par
  défaut). La mémoire GPU n'est pas observée.

Une violation donne `contract_violation`, correct faux et score 0. Le rapport
`source-guard.json` (fichier, ligne, extrait, raison) est le premier journal du
candidat : le harnais de développement le montre au modèle. Les règles actives
figurent aussi dans le contexte des modèles (`evaluation_guard`). Ce sont des
heuristiques : les passer ne prouve pas l'absence d'une autre triche.

## Persistance

`staging → planned → submitting → queued → running → confirming → completed`.
`submitting` est écrit avant la requête réseau. Après résultat inconnu,
la réconciliation cherche l'identité existante sans nouvelle soumission.
Une transition conditionnelle SQLite empêche deux lecteurs d'utiliser le même
état `planned`. Des verrous OS protègent chaque lancement et instance locale.
Avant la soumission, le plan enregistré est revu contre les arguments du lanceur
courant. Une mission `planned` n'a jamais été soumise : si son plan vient d'un
lanceur antérieur, elle revient à `staging` et un nouveau plan est préparé et
revu.

Les mises à jour par champ utilisent `BEGIN IMMEDIATE`. L'installation d'une
vue et son lien à la mission sont enregistrés ensemble. Les fichiers complets
sont publiés par remplacement atomique sur le même volume, après synchronisation
du contenu temporaire. POSIX synchronise aussi le répertoire ; Windows ne
fournit pas ici cette dernière opération. Les refus transitoires Windows ont
une reprise bornée, sans effacement du fichier précédent.

Côté moteur, l'enregistrement `active_forest:{epoch}` n'est écrit que par
`active_forest.save`, avec ses événements dans une même transaction, et n'est
interprété que par `active_forest.state` et `active_forest.read`. La lecture, la
modification et l'écriture de cet enregistrement ne forment pas une seule
transaction.

Une restauration peut être plus ancienne qu'une soumission réelle. Ses missions
inachevées deviennent `recovery_required`. « Reprendre le suivi » recherche ou
suit le job existant ; cette action ne recrée pas une allocation.
