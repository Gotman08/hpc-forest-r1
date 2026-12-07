# Changements

## À venir

- Prévision d'admission : sans échantillon de G final, un tour G est estimé sur
  la médiane des intégrations intermédiaires de la recherche (`Gm`), sinon sur
  celle des générations de recherche quand elle dépasse l'estimation initiale
  (`initial_model_seconds`, 120 s). Sur quatre missions ROMEO de 30 minutes
  (DeepSeek), l'estimation initiale prévoyait 124 s par tour G pour des tours
  réels de 100 à 1160 s, et les campagnes dépassaient leur cible de 10 à 18
  minutes. La recherche ferme donc plus tôt, pour toutes les politiques
  d'assemblage, et la cible de durée est mieux tenue.
- Assemblage final `best-graft-v1` (facultatif, `forest.integration`) : greffes
  ciblées sur le meilleur programme correct mesuré, une idée par étape, reprises
  de la branche `exp/best-graft-integration-v1`. Chaque greffe plus rapide sur ses
  échantillons de recherche est remesurée contre la base en série neuve et
  entrelacée, et n'est gardée que si la borne basse bootstrap à 95 % de son gain
  atteint le gain minimal, comme une promotion finale. Le rapport compte les gains
  de recherche rejetés par cette remesure. Le G final est la base finale : la
  dernière greffe gardée, sinon la base initiale ; une tentative rejetée ne part
  plus en confirmation obligatoire, ni dans le plan de confirmation. Voir
  [la variante](docs/variantes/best-graft-integration-v1.md).
- Exemple CUDA : `pilot.py` remplaçait `Evaluator` dans `hpc_forest.controller`,
  que le contrôleur n'utilise plus depuis le 25 octobre 2026. Une campagne
  préparée depuis classait donc ses candidats sur la durée totale du processus
  de mesure (démarrage, compilation NVRTC et contrôles compris) au lieu des
  événements CUDA, et une panne GPU (code 70) y notait le candidat 0 au lieu de
  laisser son score absent : ses résultats ne mesurent pas la métrique annoncée.
  Le pilote installe maintenant `CudaEvaluator` dans `hpc_forest.evaluator`, dont
  `create_evaluator` sert le contrôleur et le harnais, et s'arrête avant toute
  mesure si ce n'est pas lui qui serait utilisé. Comme l'évaluateur de base,
  `CudaEvaluator` laisse aussi absent le score d'un candidat dont la mesure est
  coupée par l'échéance de la campagne (`cancelled_budget`), au lieu de le
  noter 0. Le README de l'exemple décrit l'ajout de `jsonschema` et de ses cinq
  dépendances à son runtime ROMEO, dans un job sur un nœud `armgpu`.
- Application : le suivi d'une mission ROMEO lit `progress.json` en entier,
  page par page. Au-delà de 1000 lignes, il n'en lisait que le début ; une
  campagne longue, terminée, restait donc « en cours » et chaque nouvelle
  synchronisation échouait. Le journal et la dernière erreur nomment désormais
  l'erreur réelle au lieu d'`ExceptionGroup`.
- Protocole d'évaluation 2 pour les nouvelles campagnes : fautes du candidat
  notées 0 et distinguées des pannes, disjoncteur à 3 pannes consécutives,
  sorties chronométrées vérifiées, médiane et borne bootstrap après une
  remesure entrelacée, compilations dans le calme, binaire compilé depuis le
  commit et confirmation sans réponses stockées. Les campagnes existantes
  gardent le protocole 1. Voir [l'architecture](docs/ARCHITECTURE.md).
- Profils CPU : `execution_validation` accepte quatre contraintes facultatives,
  `mem_gb` (mémoire par nœud), `cpu_vendor`, `cpu_architecture` et
  `gcc_version` (version commune de `gcc` et `g++`). La preuve d'allocation
  enregistre le modèle réel du processeur. Un fabricant, une architecture, une
  mémoire demandée à SLURM ou une version de GCC différents du contrat sont un
  échec d'infrastructure sans score, avant toute mesure. Les contrats sans ces
  champs gardent leur forme normalisée. Une mission de l'application qui a un
  contrat de validation est lancée par `srun` comme un seul programme OpenMP lié
  aux cœurs, avec la mémoire demandée (8 Gio par défaut). Une telle mission
  restée « Plan prêt » (`planned`) avec un plan SLURM d'une version antérieure,
  sans ces options, échouait à chaque nouvelle revue et ne partait jamais ; ce
  plan n'a jamais été soumis, la mission revient donc à `staging` et un nouveau
  plan est préparé et revu avant la soumission. Voir
  [les profils CPU](docs/CPU_PROFILES.md).
- Cible déclarée : le champ `target_description` du contrat, ou
  `forest.target_description` dans une configuration CLI, décrit en 6 000
  caractères au plus le matériel visé par l'optimisation, distinct du matériel
  de mesure ; il est figé à la préparation et transmis à Mother, aux
  chercheurs, aux intégrations et aux analystes. Mother le reçoit dans un champ
  propre, `declared_optimization_target_as_data`, et non plus parmi ses
  observations automatiques. Sa requête change donc pour les campagnes qui
  déclarent une cible : elles forment une nouvelle série, distincte des
  campagnes lancées avant ce changement avec le même contrat. Une mission déjà
  lancée garde son moteur figé. Sans cible déclarée, la requête de Mother est
  inchangée.
- Mother : ses textes de plan, d'enquête et de revue partagent une limite de
  20 000 caractères (16 000 auparavant), annoncée dans son prompt et appliquée
  par ses schémas et ses validateurs.
- Checkout public limité au produit, à ses exemples et à sa documentation ;
  campagnes, résultats et journaux conservés localement et ignorés par Git.
- Licence MIT pour le code propre de Forest (fichier `LICENSE` et métadonnées
  du paquet).
- Outils de test ROMEO et exemple CUDA sans identifiant personnel codé en dur :
  le compte vient de `HPC_FOREST_ROMEO_USER` (outils : à défaut, utilisateur du
  job SLURM ; exemple CUDA : option `--romeo-user`, et `--remote-python` pour son
  interpréteur ROMEO). La variable sert aussi à relancer le worker d'un test déjà
  préparé. Commande `hpc-forest-r1` corrigée dans l'exemple matmul et dans le
  message d'erreur Codex.
- Historique Git réécrit le 1er novembre 2026 : `experiments/`, `evidence/` et
  `artifacts/` retirés de tous les commits publiés.
- Historique Git réécrit le 4 novembre 2026 : identifiant ROMEO de l'auteur et
  nom de son dossier personnel Windows remplacés par `user` dans toutes les
  versions des fichiers. Le dépôt GitHub a été recréé avec `main` et le tag
  `archives-forest-20261026` seulement ; aucun commit des anciens historiques
  n'y est plus accessible. La publication GitHub « Archives des expériences
  Forest — 26 octobre 2026 » et ses 7 fichiers ont été supprimés avec l'ancien
  dépôt ; leur propriétaire en garde des copies vérifiées par SHA-256. Les
  clones antérieurs à cette recréation doivent être remplacés par un nouveau
  clone, sans `git pull` ni `git push` depuis l'ancien.
- Démarrage sans données préchargées vérifié et clonage léger documenté.
- Démonstration GIF du produit et guides de contribution et de distribution.
- Thème sombre par défaut, bouton clair/sombre disponible sur tous les écrans
  et choix mémorisé dans le navigateur sans interrompre les saisies.
- Palette sombre anthracite et textes blanc cassé ; contraste renforcé des
  durées des arbres sur des étiquettes noires dans les deux thèmes.
- En-tête allégé, durées lisibles dans les arbres denses, graphiques de résultat,
  pagination de l’historique et séparation des modèles et efforts dans les paramètres.
- Identité d'implémentation du contrôleur modifiée, comme à chaque changement
  des sources Python du paquet : terminer les campagnes en cours avant la mise
  à jour. Une campagne locale commencée avec l'ancien contrôleur refuse la
  reprise et la confirmation ; `hpc-forest-r1 reliability` range les campagnes
  des deux implémentations dans des groupes distincts. Les nouveaux bundles de
  mission listent les nouveaux modules, et les nouvelles préparations copient
  un `contract_tool.py` aux octets différents, de même comportement. Voir
  [la migration](docs/MIGRATION-0.2.md#mise-à-jour-du-contrôleur).
- Configuration : des valeurs malformées qui faisaient échouer la validation
  avec `TypeError`, `AttributeError` ou `KeyError` donnent maintenant le message
  du champ, par exemple « protocol must be an object » ou « harness must be an
  object » quand ces sections ne sont pas des objets. La CLI affiche alors
  `hpc-forest: ...` et sort avec le code 2 au lieu d'une trace Python ;
  `hpc-forest-maintenance migrate-config` affiche le message et sort avec le
  code 1.
- Contraintes par champ de la configuration exprimées en parties de schéma JSON
  Draft 2020-12 (`config_schema.py`) : `jsonschema` est donc importé par tout
  processus qui charge une configuration, et les runtimes ROMEO qui exécutent le
  contrôleur doivent le contenir (version 4.26.0 dans les verrous). Sous Windows
  sans prise en charge des chemins longs, un environnement Python dont le chemin
  est trop long ne peut pas lire les schémas de `jsonschema_specifications` : la
  validation échoue alors avec `FileNotFoundError`.
- Interface : chaque valeur interpolée est échappée par défaut. Accessibilité :
  les liens de navigation gardent leur nom quand leur texte est masqué et
  signalent la page courante ; les onglets sont reliés à leur panneau ; la
  variante affichée est annoncée sans interrompre la lecture en cours ; les
  boutons de fermeture se lisent « Fermer : » suivi du titre de leur panneau ;
  la zone de dépôt est un groupe nommé sans arrêt de tabulation propre ; le
  focus est conservé entre deux rendus et placé sur la région principale après
  une navigation ; le défilement est immédiat quand le mouvement est réduit. Le
  bouton de thème a pour nom son libellé visible, « Mode clair » ou « Mode
  sombre », et décrit l'action dans son info-bulle. `styles.css` est réorganisé
  sans changement visuel.
- Interne : graphe d'import sans cycle, en couches vérifiées par les tests ;
  routes HTTP réparties par ressource ; étapes communes aux deux ordonnanceurs
  dans `research_nodes.py` ; persistance de l'enregistrement de forêt active
  confiée à `active_forest.py`, ses transitions restant dans `active_state`,
  `active_lifecycle` et `active_control` ; règles dupliquées réunies en une
  définition ; grandes fonctions découpées ; `integrate_memory` déplacé de
  `integration_policy` vers `completion`. Voir
  [l'architecture](docs/ARCHITECTURE.md#dépendances-internes).

## 0.2.0 — 28 octobre 2026

- Conseiller TabPFN retiré du paquet, des admissions, de l'instrumentation et des
  contrôles ; archives historiques préservées.
- Migration explicite vers une nouvelle configuration ou un nouveau projet.
- Recherche, mémoire de preuves et primitives de stockage regroupées.
- Écritures atomiques, mises à jour transactionnelles, transitions conditionnelles
  et verrous d'instance/lancement.
- Sauvegarde vérifiée, restauration dans un nouveau dossier et quarantaine des
  missions inachevées restaurées.
- Arrêt avec drainage et confirmation ; réconciliation explicite du suivi.
- Construction propre de wheel/sdist, inventaire de dépendances, CI et documentation.

Les performances publiées avant cette version restent celles de leurs moteurs
figés. Cette version ne revendique aucun nouveau gain expérimental.
