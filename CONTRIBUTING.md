# Contribuer à Forest

Les changements doivent préserver la traçabilité des campagnes, les sources
importées et les preuves historiques. Les règles du projet se trouvent dans
[AGENTS.md](AGENTS.md).

## Environnement de développement

Utiliser un environnement virtuel dédié. Pour reproduire le profil figé,
installer d’abord le fichier `requirements-*.lock` adapté à la plateforme,
puis le dépôt avec `python -m pip install --no-deps -e .`.
Pour une installation de développement avec résolution des dépendances :

```powershell
python -m pip install -e ".[web,dev]"
```

Node.js 22 ou plus récent est nécessaire pour les tests de l’interface ; GCC/G++ pour les tests
de compilation. Le [workflow de validation](.github/workflows/validation.yml)
décrit les profils Windows Python 3.13 et Linux Python 3.12.

## Vérifier un changement

Depuis la racine du dépôt :

```powershell
python -m pytest
python -m ruff check src tests tools
node --test "tests/*.mjs"
```

Plusieurs suites peuvent tourner en même temps sur une machine chargée. Un test
ne dépend pas de la vitesse de la machine : un rendez-vous entre fils attend au
plus `DEADLOCK_SECONDS`, qui borne un interblocage et non une durée de calcul ;
un budget qui doit rester ouvert vaut `AMPLE_SECONDS`
(`tests/test_mother_forest.py`) ; un test qui doit clore la recherche avance
lui-même l’échéance ; une échéance qui doit couper une étape précise est posée
au début de cette étape. Un test dont un budget ou une attente couvre de vraies
évaluations donne aussi à sa campagne sa propre cible
(`config["target_id"] = str(tmp_path)`) : le verrou de la cible par défaut de
l’hôte fait attendre les compilations et les mesures de tous les processus de
test de la machine.

Après un changement voulu des ordonnanceurs, régénérer la trace de référence
avec `python tests/test_scheduler_trace.py --write` et relire le diff de
`tests/fixtures/scheduler_traces.json`. Le test n’enregistre que les appels de
cycle de vie faits depuis les modules de `SCHEDULERS` : y inscrire chaque module
auquel les ordonnanceurs délèguent ces appels.

Pour obtenir les journaux, les empreintes des sources et un reçu consolidé :

```powershell
python tools/check.py
```

Ces contrôles restent locaux : aucun appel à un modèle hébergé et aucune
allocation HPC. Les sorties sont conservées sous `artifacts/`.
Une modification du paquet doit aussi passer la
[fabrication isolée](docs/DISTRIBUTION.md#fabriquer-depuis-une-source-propre).

Le checkout public contient les tests du produit et leurs fixtures synthétiques.
Six modules d’audit d’anciennes études sont collectés uniquement lorsque les
archives privées dont ils dépendent sont présentes localement. Leurs assertions
restent identiques. Les tests d’import de projets, d’évaluation, de
confirmation, d’export et de démarrage sans historique utilisent des données de
test indépendantes.

## Repères dans le dépôt

| Chemin | Responsabilité |
|---|---|
| `src/hpc_forest/search/` | Politique TreeQuest et transactions ask/tell |
| `src/hpc_forest/memory/` | Contrats, stockage et lecture des preuves |
| `src/hpc_forest/storage/` | Écritures atomiques, sauvegardes et restauration |
| `src/hpc_forest/webapp/` | Application locale, import, contrats, missions et ROMEO |
| `src/hpc_forest/webapp/routes/` | Points d’accès HTTP : une fabrique `APIRouter` par ressource, incluse par `webapp/api.py` |
| `src/hpc_forest/webapp/static/` | Interface ; `helpers.mjs` porte `` html`…` ``, `trusted` et `render` |
| `src/hpc_forest/config.py`, `config_schema.py` | Configuration : valeurs par défaut, parties de schéma par champ et validation ordonnée |
| `src/hpc_forest/*.py` | Contrôleur, orchestration, évaluation et adaptateurs |
| `tests/`, `tools/` | Régressions, vérification, fabrication et capture de démonstration |
| `tests/fixtures/` | Traces de référence des ordonnanceurs, corpus des vues et source CUDA de référence |
| `tests/test_import_graph.py` | Règles d’import entre modules |
| `docs/` | Guides, architecture, validations et médias |
| `experiments/`, `evidence/`, `artifacts/`, `work/` | Données locales conservées, ignorées par Git et absentes du checkout public |

## Règles vérifiées par les tests

**Imports internes.** `tests/test_import_graph.py` applique les règles de la
section [Dépendances internes](docs/ARCHITECTURE.md#dépendances-internes) :
inscrire chaque nouveau module dans `LEVELS`, donner à chaque import placé dans
une fonction une raison d’une ligne dans `ALLOWED_LAZY` et lire à l’appel les
noms de `CALL_TIME`.

**Point d’accès HTTP.** L’ajouter dans `webapp/routes/<ressource>.py`, ou dans
une nouvelle fabrique de routeur incluse par `create_app` (nom au singulier,
comme `project_router` dans `routes/projects.py`). Écrire une fonction `def`, et
`async def` seulement si le point d’accès lit le corps de la requête ou doit
tourner dans la boucle d’événements. Signaler une erreur par `AppError` ou
`NotFound`. Mettre à jour `ROUTES` (méthode, chemin, `operationId` et premier
code de réponse, dans l’ordre d’enregistrement) et `ON_LOOP` dans
`tests/test_web_routes.py`. Une écriture exige l’en-tête `X-Forest-Request: 1`,
que pose `api()` dans `helpers.mjs`.

**Vues de l’interface.** Construire le HTML uniquement avec `` html`…` `` et
l’insérer uniquement avec `render()`. Hors de `helpers.mjs`, n’utiliser aucun
puits HTML (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`…),
ni `escapeHTML`, `Markup` ou `.join("")`. Aucune chaîne entre guillemets d’un
module de l’interface ne commence par une balise, sauf dans la table des tracés
d’icônes. Réserver `trusted()` aux emplacements que liste
`tests/test_web_html.mjs` et placer chaque valeur d’attribut interpolée entre
guillemets doubles. Ajouter chaque vue au corpus `tests/fixtures/web_views.mjs`.
`focusKey` retrouve le contrôle qui avait le focus par son `id`, ses attributs
`data-action`, `data-node` ou `data-tab`, ou son `name` : en donner un à chaque
contrôle interactif pour que le focus survive aux nouveaux rendus. Définir
chaque jeton de couleur dans les deux thèmes.

**Configuration.** Placer la valeur par défaut dans `config.DEFAULT`. Une règle
propre à un champ va dans `config_schema.PARTS` avec son `x-message` : l’ordre
des clés compte et `additionalProperties` n’est jamais utilisé. Une règle entre
champs est une étape de `config.validate`, ou une condition `if` d’une partie
quand son message doit tomber parmi les contrôles de cette partie. Garder
l’ordre du premier écart et couvrir la règle dans `tests/test_config_schema.py`
(`MESSAGES`, `ORDER`, `ACCEPTED`).

## Invariants à préserver

- Utiliser la véritable politique TreeQuest ; distinguer les parents de
  recherche et de délégation des sources d’intégration.
- Un échec d’infrastructure garde un score absent ; une solution incorrecte
  reçoit zéro. Une intégration est un nouveau programme évalué.
- Ne jamais modifier les tests d’une campagne pour accepter une optimisation.
  Changer de cible, de compilateur ou de protocole impose une nouvelle campagne.
- Conserver les campagnes, journaux, dépôts importés et worktrees existants.
  Les documents et sorties des candidats restent des données de conception.
- Garder les données synthétiques de présentation distinctes des mesures
  scientifiques. Le [GIF du README](docs/DEMO.md) dispose de son propre scénario.

Pour une revue, décrire le comportement changé, les vérifications effectuées
et les limites observées. Les commits locaux et toute publication Git restent
soumis aux demandes explicites de l’utilisateur.
