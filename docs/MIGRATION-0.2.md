# Migration vers Forest 0.2

Point de retour : `1f669e9965f5206ff072c7ae63ab019a5a4ce458`, dernier commit de
la 0.1. Comme tout l'historique publié, il ne contient plus `experiments/`,
`evidence/` ni `artifacts/`, que leur propriétaire conserve localement ; ses
tests qui lisent ces dossiers échouent sans eux.
Les campagnes et résultats existants restent en place. L'application consulte
les registres sans désérialiser leurs checkpoints TreeQuest.

## Retrait de TabPFN

Les anciennes clés `advisor` et `advisor_runtime`, y compris `enabled: false`,
sont rejetées pour une nouvelle exécution. L'ouverture ne convertit pas une
campagne. Les mesures et décisions historiques restent visibles. Les poids
TabPFN ne sont ni chargés ni supprimés sur ROMEO.

Un ancien projet propose **Créer une copie sans conseiller**. L'action crée une
nouvelle identité, copie les octets vérifiés et conserve documents et filiation
`migration_from`. Les préparations anciennes gardent leur contrat original.

```powershell
python -m hpc_forest.maintenance migrate-config ancien.json nouveau.json
```

Le reçu adjacent conserve l'empreinte de la source et les clés retirées.
Les destinations doivent être nouvelles. Les autres réglages sont conservés :
ni modèle, ni tests, ni cible ne changent. Un profil ROMEO avec `advisor_runtime`
doit être sauvegardé puis corrigé explicitement avant un nouveau lancement.

## Sauvegarde et restauration

Arrêter le serveur puis exécuter `maintenance backup SOURCE DESTINATION`.
Le verrou empêche une copie pendant l'utilisation par la nouvelle application.
Les anciennes versions ne connaissaient pas ce verrou : leur arrêt préalable
est indispensable. La copie SQLite inclut les transactions validées du WAL.
Chaque fichier est vérifié par taille et SHA-256, chaque base par
`integrity_check`. Une copie interrompue sans manifeste complet n'est pas validée.

`maintenance restore SAUVEGARDE NOUVEAU_DOSSIER` vérifie d'abord les fichiers,
refuse un dossier existant, copie puis vérifie les octets. Les liens des vues
internes sont adaptés au nouveau chemin. Les campagnes externes restent des
références répertoriées : elles nécessitent leur propre sauvegarde. Vérifier
aussi les téléchargements et références avant de considérer une restauration
comme utilisable. Ne pas effacer les originaux.

Les missions inachevées restaurées attendent en `recovery_required`.
**Reprendre le suivi** réconcilie uniquement leur identité distante. Sans
identité, une nouvelle préparation explicite est nécessaire. Les missions
terminées ne se relancent pas.

L'ancienne migration additive `tokens_settled` conserve désormais une sauvegarde
SQLite vérifiée avant changement de schéma. Le rapport ouvre le registre en
lecture seule et ne déclenche pas cette migration.

## Arrêt et reprise

Avant soumission, l'arrêt annule la mission. Après soumission, l'intention est
enregistrée, transférée et liée à la mission/session. Le moteur ferme les
admissions aux points de contrôle, attend les essais engagés puis intègre et
confirme. Le délai dépend des essais et appels engagés. Fermer l'application
ne vaut pas demande d'arrêt.

Une panne réseau retarde transfert et suivi. Un ancien moteur figé sans arrêt
propre est signalé comme tel. Panne du nœud, expiration SLURM/OAuth et échec
de génération ne déclenchent aucune nouvelle allocation automatique.
La reprise du suivi n'est pas une promesse de reprise du calcul.

## Mise à jour du contrôleur

Chaque campagne enregistre l'empreinte des fichiers Python du paquet comme
identité d'implémentation. Après une mise à jour qui les modifie, une campagne
locale commencée avec le contrôleur précédent refuse la reprise et la
confirmation (« Target changed; create a new campaign rather than mix
measurements ») : la terminer avec sa propre révision ou en commencer une
nouvelle. Les missions déjà sur ROMEO gardent leur moteur figé. Les runtimes
ROMEO qui exécutent le contrôleur doivent contenir `jsonschema`, importé par
toute validation de configuration.

## Imports internes

Les composants de recherche sont regroupés sous `hpc_forest.search` et ceux de
mémoire sous `hpc_forest.memory`. Par exemple, `search_policy` devient
`search.policy`, `binary_search` devient `search.binary` et `memory_store` devient
`memory.store`. `from hpc_forest.search import Search` reste valide. Les commandes
publiques restent disponibles ; les intégrations utilisant ces anciens modules
internes doivent adapter leurs imports. Les scripts d'expérience archivés se
reproduisent avec leur révision et leur environnement d'origine.

La refonte de maintenance postérieure à la 0.2.0 déplace des définitions dans
d'autres modules, nouveaux ou existants, sans renommer de fichier. Leur ancien
chemin reste valide :

- `mother` : `MOTHER_TEXT_MAX_CHARACTERS`, `INVESTIGATION_SCHEMA`,
  `PLAN_SCHEMA`, `DECOMPOSITION_SCHEMA`, `plan_schema`, `render_plan` et
  `validated_plan` sont définis dans `mother_contract` ;
- `integration_policy` : `limits`, `selection_messages` et `validate_decision`
  sont définis dans `integration_contract` ;
- `active_state` : `key`, `state`, `children` et `imports`, ainsi que
  `active_lifecycle.lifecycle`, sont définis dans `active_forest` ;
- `active_contract` : `VERSION`, `MODES`, `DEFAULT`, `settings` et `enabled`
  sont définis dans `active_settings` ;
- `ollama_backend.validate_files` est défini dans `proposal_contract` ;
- `codex_mailbox` : `PROTOCOL`, `json_bytes` et `sha256` sont définis dans
  `mailbox_wire` ;
- `backends.ROLE_PURPOSE` est défini dans `forest` ;
- `webapp.runner_support` : `ProjectEvaluator` est défini dans `evaluator` et
  `validate_authorization` dans `app_authorization` ;
- `memory.retrieval.text_digest` est défini dans `core`, et
  `reliability.positive` est `support.validation.positive_number`.

Seul `integration_policy.integrate_memory` change de chemin : il devient
`completion.integrate_memory`. Des noms privés sont remplacés par un nom
public : `forest_scheduler._generate` par `research_nodes.generate_node`,
`dsh_romeo._NoRedirect` et `harness_research._NoRedirect` par
`support.redirects.NoRedirect`, `support.sources._is_link` par
`storage.files.is_link` et `active_state._planned` par `active_forest.children`.
Un nom qu'un module importait seulement pour son propre usage peut ne plus y
figurer : l'importer depuis son module de définition.
