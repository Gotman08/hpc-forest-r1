# Changements

## À venir

- Modèles : Mother et les arbres peuvent utiliser des modèles différents.
  `codex.generator_pool` n'a plus à contenir le modèle principal, et une
  liste d'un seul modèle suffit. Le modèle principal fait toujours Mother, sa
  critique, les analystes et l'assemblage final ; les arbres de recherche
  utilisent seulement les modèles de la liste. Exemple : Mother sur Amazon
  Ergo, arbres sur DeepSeek V4.1 Flash. Le lancement vérifie la passerelle
  pour le modèle principal et pour chaque générateur. Une liste réduite au
  modèle principal avec son effort est refusée : c'est le réglage par défaut.
  Le formulaire web laisse décocher le modèle principal.
- Études : un bras d'une étude (`hpc_forest.webapp.ablation`) peut fixer son
  modèle, son effort et ses générateurs. `spec-melanges-ergo-deepseek.json`
  croise le modèle de Mother et celui des arbres (DeepSeek ou Ergo), sur les
  tâches v5, 60 min, deux graines.
- Modèles dsh-romeo : Kimi K3.1 Pro (`dsh-kimi-k3.1-pro-1m`) et Amazon Ergo
  (`dsh-ergo-1m`) rejoignent DeepSeek V4.1 Flash. Les trois passent par la
  même passerelle dsh-romeo sur ROMEO, avec Codex comme programme agent, sans
  connexion ChatGPT. Ils suivent le chemin de DeepSeek : pas de schéma imposé
  quand les outils sont actifs, validation locale complète, normalisation des
  clés non déclarées et du texte trop long. Au lancement, Forest exige que
  `/v1/models` liste chaque modèle dsh-romeo de la mission et nomme celui qui
  manque, sans repli sur un autre. Efforts : none, low, high, max pour Kimi ;
  low, high, max pour Ergo, qui raisonne toujours.
- Diagnostics : chaque mission charge MAQAO 2026.1.1 de son architecture
  avant de lancer Forest, sans rien demander au profil ROMEO. Un paquet
  absent n'arrête plus la mission : ses collecteurs restent indisponibles et
  le journal le signale. `diagnostic_spack_packages` remplace la liste par
  profil, une liste vide la désactive. Avant, MAQAO devait figurer dans
  `spack_packages`, dont un échec tue le job, et aucune mission ne le
  chargeait.
- Diagnostics : `maqao-oneview` gardait un rapport vide quand la commande à
  mesurer envoyait sa sortie vers `/dev/null`, cas de toutes les tâches de
  l'ablation v5. ONE View garde maintenant sa sortie standard, où il écrit
  son rapport, et range celle du programme dans son propre journal.
  `maqao-lprof` et `maqao-oneview` échantillonnent à 1000 par seconde par
  défaut (option `sampling_rate`) : à 200, une exécution de 0,3 s sur ROMEO
  ne donnait que 57 échantillons. Vérifié sur des nœuds `x64cpu` et
  `armgpu` de ROMEO le 7 décembre 2026.

- Diagnostics : la commande à mesurer d'un projet importé peut lire un
  fichier sur l'entrée standard et rediriger sa sortie
  (`./program < data/benchmark.bin > /dev/null`). L'adaptateur la lit sans
  shell, ouvre le fichier d'entrée et la cible de sortie pour la charge et
  pour le profileur qui l'enveloppe. Avant, tout `<` ou `>` faisait refuser
  chaque collecteur (« Profiler adapter requires a direct executable
  command ») : les tâches de l'ablation v5 n'ont reçu aucun diagnostic. Les
  syntaxes restantes (tube, liste, expansion) sont refusées avec leur raison,
  et les collecteurs statiques (`compiler`, `disassembly`, `maqao-cqa`) ne
  sont plus bloqués par elles.
- Application : les missions lancées depuis l'interface chargent enfin les
  skills du projet. `prepare_project` ne posait pas `skills`, et aucune
  valeur par défaut ne l'activait : seule `init --mother-trees` le faisait.
  Mother, les arbres et l'assemblage d'une mission de l'application les
  reçoivent maintenant dans leurs instructions, comme en ligne de commande.

- Connaissances d'optimisation pour les modèles : deux skills partagés
  rejoignent ceux que chaque tour charge (Mother, arbres, assemblage).
  `diagnostiquer-goulots` donne l'ordre de travail (plafond de gain, classe
  de complexité, profil, classe de goulot, une transformation à la fois) et
  la lecture des compteurs, du passage à l'échelle en threads et d'un profil
  GPU. `catalogue-techniques-hpc` donne les familles de transformations
  (exactitude des flottants, algorithme, entrées-sorties, mémoire,
  vectorisation sous options figées, OpenMP, CUDA, portabilité).
  `planifier-optimisation` demande d'estimer le gain encore possible et des
  arbres de classes différentes ; `conduire-experience-optimisation` vise
  d'abord le plus grand gain attendu. Textes écrits pour Forest, sans copie
  d'un document tiers. L'empreinte du paquet de skills change : une campagne
  préparée avant ce changement se reprend avec l'ancien moteur.
- `hpc-forest-r1 plancher` mesure le plancher de lancement d'une tâche : la
  même commande de mesure, avec un programme C vide à la place de
  l'exécutable, entrelacée avec la référence et d'éventuels candidats. Il
  donne le plafond de la référence (gain si le calcul devenait gratuit), la
  part du plancher dans chaque temps et prévient quand une tâche plafonne
  sous x20 ou qu'un candidat est à moins de x2 du plancher. À lancer sur le
  nœud de mesure avant une étude.

- Dépendances, nouveaux fichiers et MPI d'un projet complet. Nouveaux champs
  `libraries` (FFTW, BLAS et LAPACK, HDF5, NetCDF, GSL, Eigen, Boost, MPI) et
  `python_packages`, proposés à l'import d'après les sources. Le job ROMEO
  charge chaque bibliothèque avec Spack avant la compilation et ouvre ses
  en-têtes et bibliothèques à un Makefile ordinaire (`CPATH`, `LIBRARY_PATH`,
  `LD_LIBRARY_PATH`, `<NOM>_ROOT`) ; `-lblas` et `-llapack` désignent OpenBLAS.
  Les paquets pip sont installés dans le dossier de mission, numpy et scipy
  restant ceux de Forest. Le profil ROMEO peut fixer les spécifications
  (`library_specs`). Une version peut ajouter jusqu'à 8 sources dans les
  dossiers modifiables et les nommer dans une liste de sources du Makefile ou
  du CMake ; la livraison les contient. La commande mesurée peut commencer par
  `mpirun -np N` : les processus tournent sur le nœud de la mission.
- Projet complet : l'application accepte un dossier entier en C, C++, CUDA,
  Fortran ou Python et livre la même arborescence. Un dossier du périmètre
  rend modifiables ses sources et ses fichiers de compilation, ses données et
  ses tests restent protégés ; l'import propose les dossiers de premier niveau
  et trouve un `Makefile` ou un `CMakeLists.txt` dans un sous-dossier. Une
  version ne peut changer dans un fichier de compilation que des options
  (`-O3`, `-march=native`, `-fopenmp`, `find_package(OpenMP)`…) : toute autre
  modification est refusée avant compilation. Un programme Python se mesure
  par `python3 script.py`, avec l'interpréteur de Forest (numpy, scipy), et un
  programme qui réécrit ses propres modules est refusé. Le garde anti-triche
  lit Fortran et Python. Nouveaux champs de contrat : `run_timeout_seconds`
  (120 s par défaut, 3 600 au plus), `build_timeout_seconds` (300 s) et
  `output_files`, fichiers de résultat comparés à ceux de l'original après
  chaque exécution mesurée. Un script `#!` retrouve son droit d'exécution dans
  la copie compilée.
- Recherche web : le serveur MCP `hpc_web` donne à Mother (enquête, plan),
  aux missions de recherche et à l'assemblage `web_search` (web, articles
  OpenAlex et arXiv, questions Stack Overflow), `web_read` et `web_find`.
  Seule une URL rendue par une recherche de la mission, liée par une page
  déjà lue ou tirée du catalogue officiel de `hpc_docs` se lit. Requêtes
  bornées (300 caractères, 16 recherches et 24 pages par requête modèle),
  HTTPS vers adresses publiques, cache et journal par campagne. Activée par
  défaut dans l'application ; seul le refus (`web_research: false`) entre dans
  le contrat, figé au lancement. Les requêtes quittent ROMEO, sans code ni
  données du projet.
- Application, premier utilisateur sans compétence HPC : un lancement
  impossible dit pourquoi, la commande à mesurer est vérifiée à
  l'enregistrement, les réglages d'expert passent dans un bloc replié.
  Paramètres, « Connexion à ROMEO » : seul l'identifiant est demandé, les
  chemins en sont déduits, « Tester la connexion » vérifie compte, runtime et
  passerelle DeepSeek en lecture seule. Un nouveau projet prend DeepSeek V4.1
  Flash et 16 cœurs. `output_ignore_pattern` retire les lignes de temps avant
  de comparer les sorties ; une sortie d'origine instable est signalée.
- Mother bornée (`forest.mother_planning = "bounded"`, défaut `"complete"`) :
  pas de tour d'enquête séparé, le plan reçoit le prédiagnostic et son temps
  restant, la critique ne part que si sa prévision tient dans
  `forest.mother_share` (0,10) de la durée. Étude ROMEO de 3 paires : Mother
  environ moitié moins longue avant le premier essai, gain non tranché.
- Réserve d'admission : `completion.refinement_share` (0,6) prévoit le tour
  de raffinement protégé sur sa part observée des générations de recherche,
  le premier tour G garde la prévision complète. Rejeu sur 131 missions :
  phase finale couverte 124 fois sur 131, réserve médiane 1 344 s au lieu de
  1 615 s.
- Rapport de fin : une section « Fiabilité des mesures » rapporte la remesure
  des essais qui annoncent le gain minimal pendant la recherche (réglage,
  nombre d'essais remesurés, gain gardé, gain moyen au tri puis après
  remesure), le candidat de la remesure finale, ses charges réservées et sa
  référence optimisée. « Conditions de mesure » gagne la graine de la
  campagne. Les deux lecteurs du registre transmettent l'enregistrement
  `confirmation_remeasure` de l'époque et le `search_remeasure` de chaque
  essai. Une campagne sans ces mesures garde les mêmes libellés, avec
  « absente de cette campagne », « aucune » ou « non demandée ».
- Diagnostics : MAQAO rejoint les collecteurs que chaque modèle de recherche,
  Mother et les analystes appellent par `diagnostic_collect`.
  `maqao-lprof` donne les fonctions et boucles chaudes avec leurs
  identifiants, `maqao-cqa` analyse statiquement ces boucles (ou celles d'une
  fonction) dans le binaire de diagnostic, `maqao-oneview` produit le rapport
  ONE View de niveau 1 en texte. `diagnostic_survey` inclut `maqao-oneview`.
  Les options sont typées, aucune commande libre. Un lanceur MPI et, pour
  ONE View, un protocole enveloppé sont refusés explicitement.
  `maqao@2026.1.1` existe sur `x64cpu` et `armgpu`.
- Rapport de fin de campagne : `report/rapport.md` suit un gabarit fixe que le
  contrôleur remplit depuis les preuves enregistrées, sans appel à un modèle :
  verdict, résultat, ce qui a changé, déroulement, conditions de mesure,
  arbres, coûts par phase, limites de lecture, puis les essais en annexe.
  L'ancien rapport recopiait des enregistrements JSON entiers, chemins des
  journaux compris. Le seul texte de modèle est cité tel que la campagne l'a
  enregistré (sujets des arbres, proposition de la version retenue), borné et
  neutralisé pour Markdown. Application : la page de résultat affiche ce
  rapport dans une carte « Rapport de fin » et le lien du même nom le
  télécharge en Markdown. Les deux sont remplis à chaque demande depuis la
  copie en lecture seule du registre, y compris pour une campagne terminée
  avant ce changement ; le fichier `rapport.md` de son dossier reste tel quel
  et n'est plus servi par l'application. Une campagne sans confirmation ou
  encore en cours reçoit un rapport qui n'annonce aucun résultat.
  `hpc_forest.final_report` porte le gabarit ; l'état affiché et les temps
  confirmés suivent une seule règle, commune à l'application et au rapport.
- Mesures fiables (protocole 2, nouvelles campagnes) : un candidat dont les
  trois échantillons de tri annoncent au moins `minimum_gain` est remesuré en
  série neuve entrelacée avec la référence (`protocol.search_remeasure`, 3 paires
  par défaut), et sa récompense d'arbre vient de cette série. Un gain chanceux
  n'attire donc plus l'expansion d'AB-MCTS. `protocol.holdout_benchmarks` ajoute
  des charges réservées à la remesure finale : un ralentissement significatif
  ou un échec sur l'une d'elles refuse la promotion.
  `protocol.tuned_reference_build` rapporte aussi le gain contre la référence
  compilée avec de meilleures options. L'application expose ces réglages par
  quatre champs de contrat, visibles dans le formulaire de préparation : `seed`
  (0 à 1 000 000 000, 23 par défaut, gelé dans le lancement), `search_remeasure`
  (0 à 20, 3 par défaut), `holdout_benchmark_command` et `tuned_build_command`.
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
- Prévision d'admission : sans échantillon de G final, un tour G est estimé sur
  la médiane des intégrations intermédiaires de la recherche (`Gm`), sinon sur
  celle des générations de recherche quand elle dépasse l'estimation initiale
  (`initial_model_seconds`, 120 s). Sur quatre missions ROMEO de 30 minutes
  (DeepSeek), l'estimation initiale prévoyait 124 s par tour G pour des tours
  réels de 100 à 1160 s, et les campagnes dépassaient leur cible de 10 à 18
  minutes. La recherche ferme donc plus tôt, pour toutes les politiques
  d'assemblage, et la cible de durée est mieux tenue.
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
- Garde anti-triche pour les nouvelles campagnes (`source_guard`). Avant la
  compilation, l'évaluateur rejette un candidat qui ajoute un processus, un
  accès réseau, un appel système brut, une lecture des variables `FOREST_*`, une
  écriture de fichier ou de mémoire partagée, ou un stream CUDA jamais
  synchronisé. Les interdits d'un contrat (inspection du système de fichiers, de
  l'environnement, du processus, de l'horloge) et des règles propres s'activent
  par configuration. Un plancher physique facultatif et une limite de mémoire de
  pointe, mesurée sur l'échauffement, complètent le garde. Le cas `fstat` de
  blind-generalization est rejeté automatiquement. Voir
  [l'architecture](docs/ARCHITECTURE.md#garde-anti-triche).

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
