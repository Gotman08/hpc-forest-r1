# Application — exécution autonome sur ROMEO

Le parcours **dépôt → lancement ROMEO → confirmation → téléchargement** est raccordé.
L'interface classique à cinq écrans conserve les arbres à la craie. Le produit
et son moteur portent le nom Forest.

Le thème sombre est activé par défaut. Le bouton **Mode clair / Mode sombre**
en haut à droite change l’apparence sans interrompre une saisie. Le choix est
mémorisé dans le navigateur et conservé lors des prochaines ouvertures.
La palette sombre utilise des fonds anthracite, des textes blanc cassé et des
accents bleus et verts. Les arbres conservent leur tableau noir dans les deux
thèmes, avec des durées claires sur des étiquettes noires.
L’en-tête garde uniquement ce bouton ; le modèle et la cible restent visibles
dans le contrat et les détails de mission.

Le contrôleur et le client Codex tournent dans l'allocation SLURM. Les modèles
OpenAI utilisent la connexion ChatGPT distante ; DeepSeek utilise la passerelle
dsh-romeo et ses GPU déjà alloués sur ROMEO. Après soumission, le PC affiche le
suivi sans relayer les appels au modèle.

## Démarrer

Python 3.11 ou plus récent, dans un environnement virtuel :

```powershell
python -m pip install -e ".[web]"
python -m hpc_forest.webapp --data "C:/mes-donnees/forest-app" --port 8767
```

Ouvrir http://127.0.0.1:8767. La commande `hpc-forest-app` et le script
`scripts/start-application.ps1` sont équivalents. Le serveur écoute seulement
sur l'interface locale. Ctrl+C l'arrête sans supprimer les projets ni interrompre
les jobs déjà soumis. Aucune compilation JavaScript n'est nécessaire.

L'option répétable `--campaign C:/campagnes/existante` inscrit un dossier contenant
`registry.sqlite3` en lecture seule. Les inscriptions persistent au redémarrage.

## Parcours

1. **Projet** : déposer fichier, dossier complet ou ZIP ; joindre spécifications et
   données. L'original et ses empreintes sont conservés. Le code peut être en C,
   C++, CUDA, Fortran ou Python, en plusieurs dossiers. La détection CMake/Make
   propose des commandes sans utiliser le LLM, à la racine ou dans le seul dossier
   le moins profond qui contient un `CMakeLists.txt` ou un `Makefile`
   (`cmake -S dossier -B build`, `make -C dossier`). Le périmètre proposé reprend
   les dossiers de premier niveau qui contiennent des sources, et les fichiers de
   la racine.
2. **Préparation** : renseigner compilation, tests, commande mesurée, résultat
   attendu, périmètre modifiable, cible, durée, modèle et effort. « Contrat prêt »
   indique un formulaire complet, pas des tests déjà réussis. Préparer fige les
   entrées ; **Lancer sur ROMEO** soumet le job. Un bouton de lancement désactivé
   affiche sa raison, par exemple l'absence de `romeo.json`.
   Sans tests, une exécution courte du programme sert de commande de test : la
   sortie de chaque version mesurée est aussi comparée à celle du code d'origine
   (écart relatif de 1e-9 pour les nombres), quand cette sortie ne varie pas d'une
   exécution à l'autre. Une sortie qui contient un temps écoulé varie : cocher
   « Ignorer les lignes qui affichent un temps » retire ces lignes de la sortie de
   l'original et de chaque version avant la comparaison (champ de contrat
   `output_ignore_pattern`, expression régulière Python, modifiable dans les
   réglages avancés). Si la comparaison reste impossible, les pages Mission et
   Résultats l'annoncent.
   « Cœurs pour votre programme » fixe les cœurs ROMEO donnés au programme
   pendant les mesures : 16 par défaut pour un nouveau projet, 1 pour le profil
   séquentiel historique. N cœurs réservent N+1 CPU (un pour le client du modèle)
   et fixent `OMP_NUM_THREADS=N`, sans exiger de calcul parallèle. La commande mesurée commence par l'exécutable
   compilé, ou par `python3` et le script du projet ; elle est vérifiée dès
   l'enregistrement. Chaque exécution de test ou de mesure est arrêtée après
   « Durée maximale d'une exécution » (`run_timeout_seconds`, 120 s par défaut,
   3 600 s au plus) et la mesure est répétée de nombreuses fois : viser 1 à
   20 secondes. La compilation de chaque version a sa propre limite
   (`build_timeout_seconds`, 300 s par défaut, réglages avancés). « Fichiers de
   résultat » (`output_files`) nomme jusqu'à 20 fichiers que le programme écrit :
   ils sont effacés avant chaque exécution mesurée, puis ajoutés à sa sortie,
   donc comparés à ceux de l'original avec la même tolérance. Un fichier de plus
   d'1 Mio est comparé par empreinte, à l'octet près.
3. **Mission** : suivre job, nœud, synchronisation, arbres, variantes, sources et
   mesures. Les combinaisons sont mesurées séparément. Analystes et décisions
   affichent uniquement les preuves reçues. Les durées disposent de leur propre
   espace dans les arbres ; les graphes larges se parcourent par défilement.
4. **Résultats** : temps confirmés, projet retenu, rapport et CSV. Le code devient
   téléchargeable après confirmation indépendante et finalisation. L'absence
   de gain est affichée explicitement. Deux graphiques comparent les temps
   confirmés et présentent les essais corrects, incorrects et sans verdict.
   Une comparaison non confirmée reste vide et un aperçu tronqué est signalé.
   La carte **Rapport de fin** suit un gabarit fixe : verdict, résultat, ce qui
   a changé, déroulement, conditions de mesure, fiabilité des mesures, arbres,
   coûts par phase et limites de lecture. Le contrôleur le remplit depuis les preuves
   enregistrées, sans appel au modèle ; le texte cité de la version retenue est
   celui que son générateur a enregistré avec sa proposition. Le lien
   « Rapport de fin » télécharge le même rapport en Markdown, avec la liste des
   essais en annexe. Une campagne en cours affiche un rapport provisoire qui
   n'annonce aucun résultat.
5. **Historique** : retrouver projets, dossiers préparés, missions et campagnes
   existantes, avec leurs états respectifs. La pagination propose 10, 25 ou
   50 entrées par page ; la recherche et les filtres reviennent à la première page.

## Modèles et efforts

Un nouveau projet de l'application utilise **DeepSeek V4.1 Flash 1017 · dsh-romeo · max** :
c'est le modèle des missions réelles validées sur ROMEO en décembre 2026, et la
connexion ChatGPT qu'exige GPT-6 Luna sur ROMEO peut expirer sans que le contrôle
au lancement le voie. Il demande la passerelle dsh-romeo dans `romeo.json` et un
modèle actif sur ROMEO. Un contrat enregistré sans modèle, antérieur à ce choix,
et le moteur en ligne de commande gardent **GPT-6 Luna · max**.

| Modèle | Efforts |
|---|---|
| GPT-6 Luna | low, medium, high, xhigh, max |
| GPT-6.1 Sol | low, medium, high, xhigh, max, ultra |
| GPT-6 Astra | low, medium, high, xhigh, max, ultra |
| GPT-6.1 Terra | low, medium, high, xhigh, max, ultra |
| GPT-6 Sol | low, medium, high, xhigh, max, ultra |
| GPT-5.6 Sol / Terra | low, medium, high, xhigh, max, ultra |
| GPT-5.6 Luna | low, medium, high, xhigh, max |
| GPT Daybreak Blue | low, medium, high, xhigh, max, ultra |
| DeepSeek V4.1 Flash 1017 · dsh-romeo | none, low, high, max |
| Kimi K3.1 Pro · dsh-romeo | none, low, high, max |
| Amazon Ergo · dsh-romeo | low, high, max |

Les choix OpenAI suivent le catalogue local Codex consulté le 29 octobre 2026.
La disponibilité réelle est vérifiée dans le profil distant lors du lancement.
Les efforts dsh-romeo suivent son [lanceur](https://github.com/wolf75222/dsh-romeo/blob/main/bin/dsh-romeo) ;
`none` désactive la réflexion de DeepSeek et de Kimi. Amazon Ergo raisonne
toujours : son effort ne change rien. Les menus proposent les efforts propres au modèle.
Le choix principal s'applique à Mother, à sa critique, aux analystes et aux
intégrations. L'option « Modèles des arbres distincts de Mother » choisit les
modèles des arbres de recherche, OpenAI ou dsh-romeo, chacun avec son effort.
Le modèle principal peut en faire partie ou non : Mother sur Amazon Ergo et
les arbres sur DeepSeek seul est un choix valide, comme le même modèle avec un
effort plus bas pour les arbres. Avec plusieurs modèles cochés, la recherche
choisit entre eux à chaque essai. Ces choix restent figés dans la mission ; les
modifier nécessite une nouvelle préparation. Les campagnes historiques gardent
leur modèle réel.

### dsh-romeo : DeepSeek, Kimi et Ergo sur ROMEO

Forest utilise le [fournisseur compatible Codex de dsh-romeo](https://github.com/wolf75222/dsh-romeo/blob/main/docs/clients.md)
via l'API Responses. Les conversations persistantes, sorties structurées,
contrôles et outils autorisés de Forest conservent leur chemin habituel.
Il n'est pas nécessaire d'installer DeepSeek Harness dans le job Forest.
Ces modèles tournent sur les GH200 de ROMEO et ne demandent aucune connexion
ChatGPT. Codex reste le programme agent ; seul le fournisseur change.

| Modèle | Nom servi | Fiche dsh-romeo | GPU |
|---|---|---|---|
| DeepSeek V4.1 Flash 1017 | `dsh-deepseek-v4.1-flash-1017-1m` | `dsh-deepseek-v4.1-flash-1017-1m` | 8 GH200 (2 nœuds) |
| Kimi K3.1 Pro | `dsh-kimi-k3.1-pro-1m` | `dsh-kimi-k3.1-pro-1m` | 32 GH200 (8 nœuds) |
| Amazon Ergo | `dsh-ergo-1m` | `dsh-ergo-1m` | 16 GH200 (4 nœuds) |

Les poids de Kimi et d'Ergo sont dans l'espace du projet ROMEO r260105 et
ne sont lisibles que par ses membres. Une copie personnelle d'une fiche
(caches de compilation dans son propre dossier projet) garde le même nom servi.

Sur le serveur ROMEO actuel, imposer un schéma JSON dans l'API peut empêcher
le modèle d'appeler les outils MCP. Forest transmet donc le schéma dans les
consignes du modèle et valide chaque réponse localement avec JSON Schema,
y compris les champs obligatoires, types, valeurs autorisées et bornes.
Une réponse invalide n'est pas acceptée comme proposition.

1. Installer et configurer dsh-romeo selon sa documentation. Démarrer son modèle
   séparément lorsque vous souhaitez allouer ses GPU. Forest ne lance ni
   `dsh-romeo --launch`, ni `--stop`, ni une allocation d'inférence implicite.
2. Sur ROMEO, relever l'adresse de la passerelle déjà active et enregistrer sa
   clé dans un fichier privé, accessible depuis le nœud de calcul :

   ```sh
   /apps/romeotools/romeollmtool/romeollmtool gateway status
   umask 077
   mkdir -p ~/.config/forest
   /apps/romeotools/romeollmtool/romeollmtool gateway show-key > ~/.config/forest/romeo-llm.key
   chmod 600 ~/.config/forest/romeo-llm.key
   ```

3. Ajouter au `romeo.json` de l'application cette section, en remplaçant les
   valeurs par l'adresse et le chemin absolu distants réels :

   ```json
   "dsh_romeo": {
     "base_url": "http://HOTE_PASSERELLE_ROMEO:PORT/v1",
     "api_key_file": "/home/VOTRE_COMPTE/.config/forest/romeo-llm.key"
   }
   ```

   L'hôte doit être joignable depuis les nœuds de calcul. `127.0.0.1:11318`
   désigne le tunnel du PC et ne convient pas au job autonome. Pour la passerelle
   rapide, utiliser le nom du nœud login qui l'héberge et son port configuré
   (11320 par défaut). Garder cette passerelle et le modèle actifs jusqu'à la
   finalisation de Forest. La clé elle-même ne doit jamais figurer dans le JSON.
4. Dans **Préparation → Modèle**, choisir un modèle du groupe
   **ROMEO · dsh-romeo**, puis son effort. Enregistrer, préparer un nouveau dossier et lancer la mission.
   **Paramètres** indique si la connexion dsh-romeo est configurée. Au lancement,
   Forest vérifie avec la clé distante que `/v1/models` liste chaque modèle
   dsh-romeo de la mission. Une connexion indisponible
   reste un échec d'infrastructure, sans score et sans changement de fournisseur.

Une mission exclusivement DeepSeek ne demande pas de connexion ChatGPT.
Un mélange avec OpenAI vérifie les deux accès. L'URL et le chemin du fichier de
clé sont figés dans la mission ; la clé est lue uniquement au moment de l'appel
et transmise dans l'environnement du processus Codex, jamais dans ses arguments.

Pour le backend CLI local, utiliser [configs/dsh-romeo.toml](../configs/dsh-romeo.toml)
et l'environnement exporté par `dsh-romeo --env` (`DSH_ROMEO_BASE_URL`,
`ROMEO_LLM_KEY`) dans le même terminal que Forest. Le tunnel reste requis pour
ce mode local. Sous Windows, dsh-romeo s'utilise dans un environnement Linux
compatible ; l'application Forest native peut utiliser directement la
configuration distante ci-dessus.

La compatibilité de Forest est testée avec une passerelle HTTP locale synthétique
et des invocations Codex simulées. Le client local Codex 0.165.0-alpha.1.2 a aussi
été vérifié contre une API Responses synthétique : transmission des quatre efforts,
réponse structurée et reprise dans la même conversation. Aucun résultat d'inférence
DeepSeek réelle ou de campagne HPC n'est revendiqué par ces tests.

## Configuration ROMEO

Paramètres, **Connexion à ROMEO**, écrit `romeo.json` dans le stockage de
l'application. Seul l'identifiant ROMEO est demandé. L'assistant en déduit le
dossier de travail, le profil Codex distant, le Python et le client Codex du
runtime (`/scratch_p/<identifiant>/forest-runtime`), et charge GCC 14.2.0 et
MAQAO par leurs empreintes Spack vérifiées. Le fichier du connecteur est par
défaut `~/.codex/config.toml` sur le poste : il doit déclarer `mcp_servers.romeo`.
Un enregistrement garde les autres réglages du fichier et copie l'ancien en
`romeo.json.previous`.

**Tester la connexion** passe par ce connecteur et ne fait que lire : compte,
dossier de travail, Python, client Codex, clé et passerelle DeepSeek. Chaque point
manquant est nommé avec la correction à faire. Le test reprend l'adresse de la
passerelle observée sur ROMEO, et une clé déjà enregistrée sous
`~/.config/forest/romeo-llm*.key`. Il ne lance aucun job et ne lit pas la clé.

Le fichier reste modifiable à la main, d'après
[romeo.example.json](romeo.example.json). Il désigne le connecteur MCP existant,
le répertoire de travail, le profil OAuth privé et les exécutables distants.
Il ne contient aucun jeton OAuth.

Les runtimes doivent déjà contenir les dépendances du moteur, y compris
`jsonschema`, importé par toute validation de configuration, et le client Codex
pour l'architecture cible. Installer et compiler sur les nœuds de calcul, jamais
sur le login. Pour les modèles OpenAI, la CLI officielle vérifie la connexion
ChatGPT au démarrage du job ; les identifiants restent dans le profil privé distant.
DeepSeek utilise la connexion dsh-romeo décrite ci-dessus.

`spack_packages` liste les paquets dont la mission a besoin : un échec de
chargement arrête le job. Les profileurs offerts aux modèles en restent
dehors. Le job charge MAQAO 2026.1.1 de son architecture sans jamais
s'arrêter : un échec laisse les collecteurs MAQAO indisponibles et une ligne
`[forest] outil de diagnostic non chargé` dans le journal.
`diagnostic_spack_packages` remplace cette liste (huit paquets au plus) ; une
liste vide ne charge rien. Voir [INVESTIGATION.md](INVESTIGATION.md).

Le profil validé est **CPU x86_64, GCC 14.2.0**, deux cœurs et 8 Gio : un cœur
pour le contrôleur et les programmes, l'autre pour le client du modèle. Les
mesures utilisent un cœur et une thread OpenMP/BLAS. Les attentes du modèle
expliquent une faible utilisation CPU de l'allocation.

Les fichiers temporaires du job (`TMPDIR`) vivent dans `/dev/shm/forest-<job>`.
Sur les nœuds de ROMEO, `/tmp` partage un disque système avec le spool de Slurm
(5 Go relevés sur un nœud CPU, 16 Go sur un nœud GPU), et le remplir retire le
nœud du service pour tout le monde. Ces fichiers
comptent dans la mémoire du job : un projet qui en écrit beaucoup doit demander
plus de mémoire avec `mem_gb`. Le job les supprime en sortant, même annulé. Un
arrêt par SIGKILL les laisse sur le nœud jusqu'à son redémarrage. Le verrou de
mesure reste dans `/tmp/hpc-forest-locks`, car tous les jobs d'un même nœud doivent
le partager. Une commande de projet qui écrit explicitement dans `/tmp` n'est pas
couverte.

Le GPU exige un profil ARM compatible, avec Python, Codex et CUDA.
**Le parcours GPU n'a pas été validé par cette livraison.** Sans profil,
l'option reste désactivée ; un runtime x86_64 ne fonctionne pas sur GPU ARM.

La durée choisie est le budget Forest. L'allocation réserve 30 minutes de plus
pour terminer les travaux admis et confirmer. Un superviseur impose une limite
avant la fin de l'allocation. La recherche peut s'arrêter plus tôt selon sa
politique de réserve. Aucun gain ni nombre d'essais n'est garanti. Les tokens
sont comptabilisés, sans plafond monétaire implémenté par l'application.

## Contrat du projet

Cette version accepte des sources C, C++, CUDA, Fortran (`.f`, `.for`, `.f77`,
`.f90`, `.f95`, `.f03`, `.f08`, `.fpp`, en minuscules ou majuscules) et Python
(`.py`), avec des commandes explicites de compilation, vérification et mesure.
La commande mesurée commence par le chemin relatif de l'exécutable ELF produit,
par exemple `./program 20000`, ou par `python3` (ou `python`) suivi du script du
projet, par exemple `python3 simulation/run.py 512`. Un script `./run.py` avec
une ligne `#!` est aussi un programme Python. Un programme Python sans partie
compilée n'a pas besoin de commande de compilation. Un noyau CUDA isolé doit
avoir un programme hôte et des tests.

Python : `python` et `python3` désignent, dans toutes les commandes du projet,
l'interpréteur qui exécute Forest sur ROMEO, avec numpy et scipy. Les autres
paquets du champ « Paquets Python à installer » (`python_packages`, 20 au plus,
nom pip avec une version facultative, par exemple `h5py` ou `numba==0.61.2`)
sont installés par pip au début de la mission, dans `python-packages/` du
dossier de mission ; une dépendance déjà fournie (numpy, scipy) reste celle de
Forest. L'import propose les modules importés par le code qui ne sont ni de la
bibliothèque standard, ni du projet, ni numpy ou scipy. `PYTHONPATH` du moteur
ne parvient pas au programme et les fichiers `.pyc` ne sont pas écrits. Un programme qui modifie ses propres
fichiers `.py` pendant une exécution est refusé à l'exécution suivante.

Les commandes tournent dans une copie complète du projet, refaite pour chaque
version, avec les modifications autorisées superposées. Un fichier qui commence
par `#!` y retrouve son droit d'exécution, perdu par un envoi depuis le
navigateur. Les tests et le contrat sont conservés dans le répertoire protégé.
Un dossier du périmètre rend modifiables ses sources et ses fichiers de
compilation (`Makefile`, `makefile`, `GNUmakefile`, `CMakeLists.txt`, `*.mk`,
`*.cmake`) ; ses autres fichiers (données, documents) et tout chemin qui traverse
`test`, `tests` ou `validation` restent protégés. Un fichier nommé explicitement
qui n'est ni une source ni un fichier de compilation est refusé.

Nouveaux fichiers : une version peut ajouter au plus 8 sources (C, C++, CUDA,
Fortran, Python) dans un dossier du périmètre ou dans un dossier qui contient
déjà une source modifiable, hors `test`, `tests` et `validation`, sous un nom
absent de l'original. Tout autre fichier nouveau (données, fichier de
compilation, source ailleurs) est refusé. L'archive livrée contient ces
nouvelles sources à leur place et les liste dans `forest-result.json`
(`new_files`).

Fichiers de compilation : une version ne peut y changer que des options de
compilation et d'édition de liens, par exemple ajouter `-O3 -march=native
-fopenmp`. Makefile : une affectation d'une variable d'options (`CFLAGS`,
`CXXFLAGS`, `FFLAGS`, `LDFLAGS`, `LDLIBS`, et tout nom en `*FLAGS`, `*LIBS`,
`*OPT`, `*ARCH`), ou une ligne existante, une commande de compilation par
exemple, qui ne gagne ou ne perd que des options. CMake : `set` ou
`string(APPEND)` des variables `CMAKE_<LANG>_FLAGS*` et `CMAKE_*_LINKER_FLAGS*`,
`CMAKE_BUILD_TYPE`, `CMAKE_INTERPROCEDURAL_OPTIMIZATION`,
`CMAKE_CUDA_ARCHITECTURES`, `add_compile_options`, `add_link_options`,
`target_compile_options`, `target_link_options`, `find_package(OpenMP)` et
`target_link_libraries` vers `OpenMP::OpenMP_<LANG>` ou `m`. Toute autre
modification (recette, cible, source, test, commande personnalisée, expression
génératrice, `$(shell …)`) est refusée par la compilation protégée avant tout
appel au compilateur. Seule exception : une nouvelle source de la version peut
être nommée dans une liste de sources (`SRC`, `SOURCES`, `OBJ`, `OBJECTS`,
`MODULES`…, y compris `SRC += nouveau.c`), dans une règle de dépendance sans
recette (`nouveau.o: nouveau.f90 maillage.o`), dans une commande de compilation
existante, ou en CMake dans `add_executable`, `add_library`, `target_sources`. Les options qui injectent du code ou changent d'outil sont
refusées aussi : `-include`, `-imacros`, `-B`, `-specs`, `-fplugin`, `-wrapper`,
`-o`, `-x`, `-Xlinker`, `-Wl,--wrap`, `-Wl,--defsym`.

Le moteur utilise un préfixe interne `src/` ; l'archive livrée restaure les chemins
initiaux et conserve les tests et autres fichiers du projet. Les modèles lisent le
projet complet, fichiers protégés compris, avec l'outil `diagnostic_source`.

Le garde anti-triche lit les sources C, C++, CUDA, Fortran et Python. Pour Python :
processus (`subprocess`, `os.system`, `os.fork`…), réseau (`socket`, `urllib`,
`requests`…), écritures (`open` en écriture, `pathlib`, `numpy.save`, `pickle.dump`,
`shutil`, `tempfile`, `sqlite3`, `h5py`…), `/tmp` et `/dev/shm`, variables `FOREST_*`.
`multiprocessing` et `concurrent.futures` restent permis. Pour Fortran :
`execute_command_line`, `system`, `OPEN` sans `ACTION='READ'`, les interfaces
`BIND(C, NAME=…)` vers `fork`, `socket`, `syscall`… Comme en C, une règle ne vise
que ce que le programme d'origine ne faisait pas déjà. Les restrictions
facultatives du contrat ne lisent que C, C++ et CUDA.

Les cahiers des charges TXT, Markdown, PDF textuel ou DOCX sont extraits comme
données de conception, avec une limite totale de 60 000 caractères. Un document
illisible n'est pas ignoré silencieusement. Les pièces jointes de test sont
accessibles par leur nom dans `$FOREST_ATTACHMENTS` ; les commandes doivent les
référencer pour qu'elles soient effectivement utilisées.

La correction signifie que la commande de test fournie réussit ; sa couverture
détermine la portée de cette validation. La mesure porte sur la commande de
benchmark complète, shell et démarrage du programme compris, mais exclut le
démarrage de l'adaptateur Python. Ce n'est pas automatiquement le temps d'un
noyau CUDA seul. Référence et candidats partagent le contrat et la machine.

Quatre champs facultatifs du contrat servent la fiabilité des mesures. Le
formulaire de préparation les range dans le bloc replié « Réglages avancés » :
la graine et la remesure dans la carte « Stratégie de recherche », la charge
réservée et la compilation optimisée dans « Mesures complémentaires ». Ce bloc
contient aussi la configuration et validation et la stratégie de recherche. Il
s'ouvre seul quand le contrat enregistré s'écarte des valeurs par défaut, ou
quand un de ses champs est invalide. `seed` fixe la graine de la campagne (entier de 0 à
1 000 000 000, 23 par défaut) ; elle est gelée dans le lancement, ce qui permet
de répéter une mission sous plusieurs graines. `search_remeasure` (entier de 0
à 20, 3 par défaut) donne le nombre de paires neuves, entrelacées avec la
référence, mesurées pour un essai de recherche qui annonce au moins le gain
minimal ; sa récompense vient de cette remesure, et 0 la désactive.
`holdout_benchmark_command` est une charge réservée : une commande qui lance le
même exécutable sur une autre entrée, jamais chronométrée pendant la recherche.
La confirmation finale la mesure, et un vainqueur qui y échoue ou y ralentit
significativement n'est pas promu. `tuned_build_command` compile l'original
avec des options plus fortes, par exemple `-O3 -march=native` ; la confirmation
finale rapporte aussi le gain du vainqueur contre cette référence, sans changer
la décision de promotion.

Un projet à plusieurs modules conserve ses fichiers de configuration, ses
bibliothèques intégrées et son système de compilation. Le contexte source donné
aux modèles contient les fichiers du périmètre modifiable ; le reste se lit avec
`diagnostic_source`.

Bibliothèques externes (`libraries`) : FFTW, BLAS et LAPACK (OpenBLAS), HDF5,
NetCDF en C et en Fortran, GSL, Eigen, Boost, MPI (Open MPI). L'import coche
celles que nomment les sources et les fichiers de compilation (`#include
<fftw3.h>`, `use hdf5`, `include 'mpif.h'`, `-llapack`, `find_package(HDF5)`,
`mpicc`, `import mpi4py`). Le job les charge avec `spack load --first <spec>`
avant toute compilation, puis ajoute l'`include`, le `lib` et le `lib64` de
chaque préfixe chargé à `CPATH`, `LIBRARY_PATH` et `LD_LIBRARY_PATH`, et écrit
le préfixe dans `<NOM>_ROOT` (`FFTW_ROOT`, `OPENBLAS_ROOT`, `HDF5_ROOT`,
`MPI_ROOT`…) : un Makefile ordinaire trouve en-têtes et bibliothèques sans
changement. Avec OpenBLAS, `-lblas`, `-lcblas`, `-llapack` et `-llapacke`
pointent vers `libopenblas` quand le préfixe ne les fournit pas. En Fortran, les
modules `.mod` d'une bibliothèque se lisent avec `-I$(HDF5_ROOT)/include` ou le
compilateur `h5fc`. Une bibliothèque introuvable arrête la mission avant la
compilation, avec son nom. Le profil ROMEO peut fixer la spécification Spack de
chaque bibliothèque : `"library_specs": {"fftw": "fftw@3.3.10", "mpi":
"openmpi@4.1.6"}`. Le fichier `libraries.json` du dossier de mission garde ce
qui a été chargé.

MPI : la commande mesurée peut commencer par `mpirun` ou `mpiexec` avec `-np N`
(ou `-n N`, de 1 à 512) et, au besoin, `--bind-to`, `--map-by`, `--rank-by`,
`--oversubscribe`. `srun` est refusé : le programme tourne déjà dans la
réservation de la mission. La bibliothèque MPI est ajoutée d'office. Les
processus restent sur le nœud de la mission : les variables `SLURM_*`, `PMI_*`
et `PMIX_*` sont retirées de l'environnement du projet, pour que `mpirun`
lance ses processus localement. Choisissez autant de cœurs que de processus
multipliés par leurs fils. Les outils de diagnostic lancent le programme sans
`mpirun`, en un seul processus.

Limites actuelles pour les projets complets : les liens sont refusés ; au-delà
de 64 000 caractères de sources modifiables, les générateurs reçoivent la liste
des fichiers et les lisent page par page, et la Mère au-delà de 128 000 ;
chaque proposition réécrit des fichiers entiers, 20 au plus et 1 Mio en tout ;
MPI reste sur un seul nœud ; une bibliothèque hors du catalogue ne se charge que
par les paquets Spack du profil ROMEO. Le dépôt accepté
n'est donc pas une garantie que sa recherche pourra démarrer. La reconstruction
d'un projet importé et son optimisation autonome sont des étapes distinctes.

## Conservation et reprise

Stockage par défaut : `~/.hpc-forest/application/`.

```text
application.sqlite3                  projets, contrats et suivi
projects/<id>/source/                fichiers initiaux
projects/<id>/attachments/           documents
prepared/<id>/input.zip              entrées figées
missions/<id>/bundle.zip             moteur et entrées figés
missions/<id>/slurm-plan.json        script et ressources exacts
missions/<id>/view-<id>/             preuves reçues et résultat
romeo.json                          chemins de connexion et runtimes
```

Chaque mission possède une mémoire et un répertoire neufs. Aucun contexte d'une
autre recherche ni jeton OAuth n'est copié. Les SHA-256 sont vérifiés à la
préparation, au transfert et sur le nœud. Le moteur distant reste figé si le
dépôt local évolue pendant le calcul.

Le plan SLURM est contrôlé avant soumission. Un index persistant interdit deux
lancements du même dossier. Après une réponse réseau perdue, l'application
recherche le job existant ; elle ne répète pas une soumission à l'aveugle.

Le superviseur exporte une sauvegarde SQLite cohérente et les sources consultables.
Suivi et transferts reprennent au redémarrage du serveur local. Une erreur de
lecture du scheduler ne prouve pas un échec ; un transfert retardé ne devient
pas un succès fictif. Une fois reçus, les livrables restent disponibles localement.

**Limite :** panne du nœud, expiration SLURM/OAuth ou perte du processus distant
n'entraînent pas de nouvelle allocation automatique. L'échec est signalé et
les preuves sont conservées. Cette version assure l'indépendance du PC et
la reprise du suivi, pas une tolérance à toutes les pannes du calculateur.

Import : 2 000 fichiers, 64 Mio transférés, 256 Mio décompressés, 32 Mio par fichier.
Liens, traversées et collisions sont refusés ; métadonnées Git et caches ignorés.
Les commandes ne s'exécutent que dans le job après lancement, jamais à l'import.
Les brouillons non enregistrés restent dans l'onglet ; les contrats sauvegardés
survivent au redémarrage.

Les registres sont consultés en lecture seule, sans désérialiser les checkpoints
TreeQuest. Affichage limité à 3 000 essais, 100 événements et 1 000 évaluations ;
sources : 200 fichiers de 256 Kio par variante. Au-delà de 3 000 essais, le CSV
est désactivé pour éviter de présenter un export partiel comme complet.

L'application personnelle contrôle l'hôte, l'origine des écritures et les tailles
des requêtes. Elle n'est pas conçue pour l'exposition publique ou plusieurs utilisateurs.

## Configurer la validation de l'exécution

Le formulaire de préparation propose **Configuration et validation**. Un contrat
optionnel fixe les CPU réservés, les processeurs physiques, le nombre maximal de
threads matériels par cœur et le placement. Il distingue cette allocation du
nombre de threads qui doivent réellement calculer. Le contrat actuel prend en
charge un nœud CPU ; MPI multi-nœuds et GPU nécessitent un autre adaptateur.

Par exemple, une allocation peut réserver 192 cœurs sur deux processeurs et
exiger 32 threads de calcul. `execution_validation.required_threads` exprime
cette exigence, indépendamment de `cpus_per_task`. Les valeurs ne sont pas liées
à un problème particulier. Le mode `not_required` vérifie les ressources sans
imposer le parallélisme ; `gnu_openmp_required` exige une équipe GNU OpenMP
observée avec la taille, le placement et le travail CPU demandés.

Les exigences sont figées avant la campagne et reprises dans la configuration
distante. Une exécution instrumentée séparée observe les équipes, leur affinité
et leur temps CPU hors synchronisations interceptées. Les mesures officielles
s'exécutent sans cette instrumentation. Les boucles combinées et les sections
utilisent des points d'entrée distincts de la [bibliothèque GNU OpenMP](https://gnu.googlesource.com/gcc/+/trunk/libgomp/loop.c),
également couverts par la sonde. Un point d'entrée explicitement non pris en
charge reste sans score. Le temps CPU seul ne prouve pas qu'une instruction
contribue au résultat : les travaux artificiels doivent être exclus par revue
des sources. La justesse continue d'être contrôlée par les tests protégés.

Les fiches de mission, d'essai et de résultat affichent séparément les exigences,
l'allocation observée et la preuve du programme. Les campagnes antérieures sans
contrat restent « parallélisme non vérifié ». L'original séquentiel peut servir
de référence ; il ne peut pas devenir le gagnant d'une campagne qui exige du
calcul parallèle. Une autre configuration exige une nouvelle campagne.

Les contraintes facultatives `mem_gb`, `cpu_vendor`, `cpu_architecture` et `gcc_version`
permettent de demander une mémoire explicite et de vérifier la famille de
machine et la version de GCC avant toute mesure. Le plan est lancé avec une affinité CPU via `srun`
lorsqu'un contrat de validation est présent. Le modèle réel du processeur est
conservé dans les preuves ; les anciens contrats sans ces champs restent
inchangés. Voir [les profils CPU proches d'une cible externe](CPU_PROFILES.md)
pour préparer une approximation matérielle sans confondre ses scores avec
ceux de la machine cible.

## Vérifier

Les contrôles ci-dessous utilisent les fixtures du produit. Les reçus et
anciens calculs restent dans les archives locales de leur propriétaire.

```powershell
python -m pip install -e ".[web,dev]" httpx
python -m pytest
python -m ruff check src tests
node --test "tests/*.mjs"
python -m build --wheel
```

Les tests locaux utilisent des connecteurs simulés, sans allocation ni modèle.
Les exécutions réelles et leurs identifiants sont documentés séparément.

## Arrêter, sauvegarder et restaurer

« Arrêter et confirmer » annule une mission encore non soumise. Après soumission,
le moteur 0.2 ferme les admissions, termine les essais engagés puis effectue la
confirmation. Une demande et sa transmission sont conservées séparément ; une
réponse réseau perdue n'autorise ni une nouvelle mission ni une resoumission.
Les anciens moteurs figés restent inchangés et ne prennent pas en charge cette
commande. « Reprendre le suivi » réconcilie un job connu, sans nouvelle allocation.

Une seule instance peut utiliser un stockage donné. Arrêter le serveur local
avant une sauvegarde. La commande de maintenance vérifie SQLite et les fichiers,
puis restaure uniquement vers un répertoire neuf. Les missions inachevées passent
en attente de réconciliation. Les campagnes externes sont répertoriées et doivent
être sauvegardées séparément. Voir [MIGRATION-0.2.md](MIGRATION-0.2.md).

Les contrats contenant l'ancien conseiller sont consultables mais refusés pour
un nouveau lancement. L'interface propose une copie migrée du projet, en laissant
les sources et contrats historiques intacts. Un contrat migré garde son modèle.

Suites possibles : profil GPU ARM, reprise distante après panne du nœud et
limites de coût. La stabilisation n'ajoute pas de nouvelle mesure de performance
ROMEO et ne valide pas un service pour plusieurs utilisateurs.

