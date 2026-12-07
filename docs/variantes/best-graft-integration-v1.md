# Variante `best-graft-integration-v1` : assemblage glouton sur le meilleur programme

Politique d'intégration finale `forest.integration = "best-graft-v1"`. Elle est absente par
défaut. Elle remplace la seule étape d'assemblage, après la fermeture définitive de la
recherche. Le plan de Mother, les N arbres AB-MCTS-A, le mode actif et la confirmation
indépendante sont inchangés.

## Hypothèse

Améliorer pas à pas le meilleur programme avec les idées des autres arbres réduit le
facteur perdu à l'assemblage, sans perte du gain final. Chaque greffe est une
modification ciblée. Elle n'est gardée que si elle est mesurée plus rapide au-delà du
seuil. Les idées neutres ou délétères sur une base plus faible sont retestées sur la base
courante.

Constat de départ : dans 2 recherches sur 8, le gain livré reste ×1,64 et ×1,42 sous l'idéal « 2 ×
meilleur noyau série ». C'est un contrefactuel : G y dépasse tout programme mesuré avant l'assemblage.
L'hypothèse est préenregistrée (variante V4) dans `docs/ETUDE-POLITIQUES-VARIANTES.md`,
sur la branche `etude/politiques-foret`.

## Mécanisme

La boucle se trouve dans `completion._best_graft`. Elle est appelée par
`completion.finalize`, comme `pairwise` et `memory-guided-v1`. Elle utilise la même
conversation Mother, la même réclamation de l'état `postprocess:{epoch}` et la même
protection de reprise : un appel réclamé n'est jamais rejoué.

1. **Base initiale.** C'est le programme correct mesuré le plus rapide de l'époque, parmi
   les essais de recherche et les intégrations intermédiaires Gm. Le classement suit le
   centre de mesure du protocole : la médiane en protocole 2, la moyenne en protocole 1
   (`support.protocol.reference_seconds`). Sans programme valide, la référence sert de base.
2. **File des candidats.** Elle est figée au départ (`graft_plan`) et suit cet ordre :
   1. le meilleur programme de chaque autre arbre (recherche et Gm), du plus rapide au
      moins rapide ;
   2. les idées du registre, c'est-à-dire les autres essais de recherche corrects.
      Chacun porte son hypothèse, ses transformations et son effet mesuré contre sa
      propre base : son parent de recherche, sinon sa base de branche, sinon la
      référence. Cet effet est classé bénéfique, neutre ou délétère, avec le même seuil
      que les greffes. Le plus grand gain passe en premier. Les idées neutres et
      délétères restent dans la file pour être retestées.

   Un code identique (même `tree_hash`) n'apparaît qu'une fois.
3. **Une étape.** Le contrôleur prend le premier candidat que la base courante ne
   contient pas encore. La lignée de la base comprend la base elle-même, ses parents de
   recherche, ses bases et les sources retenues par ses intégrations, de proche en proche.
   Les candidats déjà contenus sont sautés et notés dans `skipped_ids`. Mother reçoit
   ensuite :
   - le code exact de la base, comme source courante de son arbre de travail ;
   - les fichiers complets de la base et du candidat (`sources[].files`), sans diff tronqué ;
   - leurs transformations et leurs mesures ;
   - le bloc `integration_graft` : base, candidat, effet sur sa propre base et règle
     d'acceptation.

   La consigne lui demande une modification ciblée de la base qui intègre ce seul
   candidat. Sans aucun candidat, la première étape fait une amélioration ciblée de la base
   elle-même : l'assemblage tente toujours au moins un programme.
4. **Nouvel essai.** Le résultat est un nouveau programme. Il est compilé, vérifié et
   mesuré dans son propre arbre `e{n}:G-graft-{k}`. Ses liens restent distincts :
   - `parent_id` est nul (racine de son arbre TreeQuest) ;
   - `base_commit` et `base_source_id` désignent la base courante ;
   - `sources` vaut `[base, candidat]`, réduit ensuite aux `sources_kept` que déclare
     Mother, comme pour `pairwise` ;
   - la liste offerte reste dans `steps[].input_ids`.

   Seul l'arbre G reçoit la récompense. Aucun score n'est recopié dans les arbres sources.
5. **Verdict** (règle `paired-remeasure-v1`, décision du contrôleur, jamais une récompense).
   Il a deux temps.
   - **Écran** (`graft_verdict`, sur les échantillons de recherche). Une greffe incorrecte,
     non mesurée, en doublon ou pas plus rapide que la base s'arrête là, sans nouvelle
     mesure. Le motif est noté parmi `incorrect`, `unmeasured`, `not_faster` et
     `duplicate_without_new_measurement`. L'écran note aussi l'ancien seuil
     `max(minimum_gain, 2 × σ_rel)`, pour information seulement.
   - **Remesure appariée** (`_remeasure_graft`, `graft_decision`). Toute autre greffe est
     remesurée contre la base courante, comme le vainqueur d'une promotion finale :
     `Evaluator.remeasure` recompile les deux programmes depuis leurs commits dans des
     worktrees neufs (`worktrees/graft-e{n}-{k}-base` et `-graft`), dans la phase `graft`,
     puis prend `confirmation_repetitions` échantillons entrelacés dans un ordre tiré au
     hasard. Les sorties chronométrées de la greffe sont comparées à celles de la base.
     La greffe devient la nouvelle base seulement si la borne basse bootstrap unilatérale à
     95 % de son gain médian (`support.gains.gain_lower_bound`) atteint `minimum_gain`. La
     graine vaut `seed + 1000 × époque + étape`. Motifs : `lower_bound_reaches_minimum_gain`,
     `lower_bound_below_minimum_gain`, `remeasure_incorrect` (la greffe échoue ou change
     de sortie pendant la série) et `remeasure_unavailable` (panne de mesure : aucun score ne
     change, la base reste, la boucle continue).

   Raison : un écran sur 3 échantillons bruités laisse passer des gains dus au bruit, et ces
   faux gains s'additionnent d'une greffe à l'autre (malédiction du gagnant cumulée, voir
   `forest-critique.md`). La série neuve est indépendante de celle qui a choisi la greffe.
   Le temps de chaque série est enregistré sous `graft_remeasure` et entre dans les
   prévisions.
6. **Bornes.** La boucle s'arrête au premier des événements suivants :
   - la file est épuisée ;
   - `independent_budget.assembly_admission` refuse une étape facultative. Les étapes
     réservées (`graft_steps()["reserved"]`) ne passent pas par cette admission : la
     recherche a fermé assez tôt pour elles, elles tournent donc même en retard, comme une
     génération admise. Avant ce choix, une première étape plus longue que prévu (réparation
     par le harnais) annulait la seconde étape réservée, et le temps réservé restait inutilisé ;
   - la limite est atteinte.

   Les bornes viennent de `independent_budget.graft_steps`, construit sur
   `integration_contract.limits`. La même fonction sert à la boucle, aux réservations
   (`postprocess:e{n}:graft:{k}`, dans l'ordre strict) et aux deux prévisions
   (`forecast_independent` et `adaptive_budget.forecast`). Le budget d'appels ne dépasse
   pas celui de l'intégration témoin :
   - au plus `memory.assembly_rounds` tours de code (3 par défaut), autant que
     `memory-guided-v1` ;
   - aucun tour de sélection, puisque le contrôleur ordonne les candidats ;
   - la prévision réserve les tours requis du témoin pour la même configuration : 1, ou 2
     en mode actif `full` avec `closure_guards`, comme `required_assembly_rounds`. Les
     autres étapes restent des admissions facultatives ;
   - chaque étape compte aussi sa remesure appariée (`graft_remeasure`, sinon le coût de
     confirmation de deux programmes) : dans `assembly_admission` pour l'étape qui commence
     et les étapes requises restantes, et dans les deux prévisions. Dans
     `forecast_independent`, la remesure des étapes réservées prend la place des secondes
     de sélection du témoin ci-dessous ; la réserve ne grandit que si elle coûte plus ;
   - `forecast_independent` réserve aussi les secondes de sélection typiques du témoin
     (`witness_selection_seconds`) : 60 s, ou 90 s avec `closure_guards`, avant la marge de
     1,25. La variante n'a pourtant aucun tour de sélection. Ainsi, les deux bras d'une paire
     gardent la même fenêtre de recherche, et leur gain final reste comparable. Ces secondes
     ne deviennent jamais un appel : elles restent du temps d'assemblage.
7. **Fin.** Le G final (`postprocess.mission_id`) est la base finale, c'est-à-dire le
   programme que l'assemblage livre : la dernière greffe gardée, sinon la base initiale.
   Il reçoit la confirmation indépendante obligatoire. Une tentative rejetée, en échec ou
   interrompue ne le remplace jamais. Sans greffe gardée, la base initiale figure déjà en
   général dans le plan de confirmation : aucun créneau supplémentaire n'est pris. Avant
   cette règle, la confirmation obligatoire partait sur la dernière tentative, même
   rejetée (job ROMEO 852125 : trois greffes pas plus rapides, la troisième confirmée puis
   « non retenue »). Seul cas restant : sans aucun programme de recherche valide, la base
   est la référence, et la dernière tentative reste le G final, comme pour
   `memory-guided-v1`. Le programme retenu reste le meilleur programme confirmé : le
   contrat de fin de recherche ne change pas.

   Une greffe non gardée n'entre pas dans le plan de confirmation, même si ses
   échantillons de recherche la classent en tête. La remesure appariée l'a jugée contre
   sa base avec le test d'une promotion finale : cinq échantillons de confirmation ne
   rouvrent pas ce verdict. Constat du job ROMEO 852170 : une greffe rejetée (gain 1,7 %,
   borne basse 1,0 %) était confirmée la plus rapide et retenue comme version finale.

## Activation

- **Moteur.** Mettre `forest.integration = "best-graft-v1"` dans la configuration. Il faut
  `forest.policy = "mother"` et `forest.conversation = "persistent"`.
  - La valeur est validée strictement par `forest.validate_forest` : un nom inconnu est
    refusé.
  - Elle est versionnée dans `control_versions` (`{"integration": "best-graft-v1"}`),
    seulement quand elle est présente. Une campagne enregistrée sans ce contrat n'est
    jamais reprise sous cette politique.
  - La CLI ne fournit pas d'option, car `--mother-trees` remplace tout le dict `forest` :
    passer par un fichier de configuration complet.
- **Application.** Le champ facultatif `forest_integration` du contrat de projet
  (`webapp/projects.py`, `OPTIONAL_CONTRACT_FIELDS`) accepte `"best-graft-v1"`.
  - Le témoin `"memory-guided-v1"` est normalisé en absence du champ : le contrat par
    défaut est textuellement inchangé.
  - `freeze_bundle` recopie le champ dans `launch.json`. `prepare_project` vérifie
    l'égalité entre contrat et lancement, puis l'applique au dict `forest`.
  - Le champ n'entre pas dans l'énoncé de Mother : les deux bras d'une paire reçoivent le
    même plan d'entrée.
  - Le formulaire du projet a un choix « Assemblage final », dans la carte « Stratégie de
    recherche » : « Guidé par la mémoire (défaut) » ou « Greffes remesurées sur le meilleur
    programme ». Le choix par défaut envoie `memory-guided-v1`, que le serveur enregistre
    comme un champ absent. Une valeur inconnue n'est pas proposée : enregistrer revient au
    défaut. Le résumé de la mission préparée montre une intégration non par défaut. On peut
    aussi poser le champ par `PUT /api/projects/{id}/contract`.
  - Un `PUT` sans le champ le conserve. Pour revenir au témoin, envoyer
    `forest_integration: "memory-guided-v1"`.
- **Rapport.**
  - `experiments.json` porte `forest_integration`, avec la politique, le contrat
    enregistré, les bases initiale et finale, le nombre d'étapes, les compteurs du mécanisme
    (`mechanism`) et le facteur perdu.
  - `postprocess.steps[]` porte, pour chaque étape, la base, le candidat, `input_ids`,
    `skipped_ids`, le verdict, le seuil, les mesures et `base_after_id`.
  - `rapport.md` montre une table des étapes, les compteurs et le facteur perdu.
  - `mechanism` dit jusqu'où la boucle a opéré, à lire avant de conclure sur une paire :
    meilleurs d'autres arbres dans la file et essayés, idées du registre dans la file et
    essayées, dont neutres ou délétères (`registry_ideas_retested`), et greffes gardées.
    Une étape compte dès qu'elle a un verdict : un échec d'infrastructure n'a rien essayé.

## Facteur perdu à l'assemblage

`reporting.assembly_loss` calcule (meilleur K des finalistes × meilleur √P des finalistes)
/ gain du programme retenu.

- Les finalistes sont le meilleur programme de chaque arbre avant l'assemblage, recherche et
  Gm, les mêmes que pour `graft_plan` (`forest.pre_assembly_programs`, `forest.tree_leaders`).
  Les greffes et le G final n'en font pas partie. Le plan de confirmation n'entre pas en jeu :
  il garde les programmes les plus rapides, alors qu'un programme fort seulement en K ou
  seulement en √P est justement ce qu'un assemblage peut perdre.
- K est le gain à 1 thread sur la référence. √P est le facteur supplémentaire à p threads,
  p étant le plus grand nombre de threads mesuré. Les deux viennent des configurations
  appariées des échantillons de recherche du finaliste et de la référence
  (`performance_evidence.thread_decomposition`), comme dans l'étude.
- Le gain retenu est celui de `best_confirmed`.
- Sans chiffre calculable, le facteur vaut `unavailable`, avec l'une de ces raisons :
  - `no_confirmed_program` : aucun programme confirmé dans l'époque ;
  - `no_finalist` : aucun programme correct mesuré avant l'assemblage ;
  - `timing_logs_unavailable` : un échantillon d'un finaliste ou de la référence est absent,
    hors de la campagne ou trop long pour être lu en entier. `program_ids` nomme ces
    programmes. Aucun chiffre partiel n'est calculé ;
  - `no_thread_configurations` : le protocole n'expose pas de configurations appariées à 1 et
    à p threads.
- L'évaluateur enregistre des chemins absolus. Une campagne déplacée ou téléchargée retrouve
  ses échantillons sous le dernier segment `logs/` de ces chemins, dans sa racine courante.
- C'est un chiffre descriptif, jamais un score ni une somme de gains.
- La fonction s'applique à toute campagne, témoin compris. On l'appelle sur le registre en
  lecture seule (`Registry(…, readonly=True)`) pour mesurer le témoin d'une paire.

Rejouée sur les 12 recherches archivées de l'étude, la fonction retrouve le K et le √P
attendus pour chacune. Elle donne ×1,73 pour GEMM r2 avec conseiller et ×1,43 pour
Black–Scholes r2 avec conseiller, les deux pertes de départ. Les 10 autres vont de ×0,46 à
×1,05. Le tableau de l'étude affiche ×1,66 et ×1,41 pour ces deux pertes, avec deux écarts de
définition : il fixe √P à 2, et son dénominateur est une remesure commune, pas
`best_confirmed`. Une comparaison entre campagnes doit donc lire le même dénominateur des deux
côtés. Ce rejeu valide la mesure, pas la variante.

## Invariants

- AB-MCTS-A reste le vrai `treequest.ABMCTSA` : chaque greffe est la racine d'un arbre G
  neuf, et aucune politique n'est remplacée.
- Un échec d'infrastructure laisse le score absent : pas de `tell`, retour au checkpoint.
  L'étape est marquée `failed` et la finalisation s'arrête, comme pour les autres
  politiques. La base reste la dernière greffe gardée, ou la base initiale, et elle reste le
  G final. Une étape n'est notée `final` que si la base est la référence : la tentative est
  alors le G final, comme pour `memory-guided-v1`. Elle passe en confirmation, ou la
  confirmation obligatoire est marquée `unavailable` si elle n'a produit aucun commit.
- Une greffe incorrecte reçoit le score 0 et ne remplace pas la base.
- Les liens restent distincts : `delegation_parent`, `parent_id` (nul), `base_source_id`,
  `sources` et `source_commits`.
- Les politiques par défaut, `pairwise` et `memory-guided-v1`, ne changent pas : mêmes
  prompts, mêmes états, mêmes clés et mêmes traces d'ordonnanceur.
- Aucune recette propre à un projet, aucun nouveau plafond de tokens ni de durée.

## Tests

`tests/test_best_graft_integration.py` contient :

- validation stricte, versionnage et absence par défaut ;
- verdict au centre du protocole avec le seuil de bruit ;
- ordre de la file, effets sur la propre base et lignée ;
- bornes partagées par les réservations et les deux prévisions ;
- même fenêtre de recherche pour les deux bras d'une paire ;
- consigne réservée aux tours de greffe ;
- facteur perdu sur des configurations à 1 et 4 threads, avec le meilleur K hors du plan de
  confirmation, sur une campagne déplacée et avec des journaux illisibles ;
- compteurs du mécanisme ;
- bout en bout, avec vraie compilation et vrai TreeQuest :
  - une greffe gardée, une greffe incorrecte notée 0, une greffe sous le seuil de bruit ;
  - les liens de chaque étape ;
  - les arbres sources intacts ;
  - la même conversation Mother ;
  - la confirmation du G final et la reprise sans rappel ;
  - sans greffe gardée, la base initiale confirmée comme G final, sans créneau en plus ;
  - la greffe rejetée, la plus rapide en recherche, absente du plan de confirmation ;
  - l'interruption à la dernière étape, qui laisse la greffe gardée comme G final ;
  - l'arrêt par admission et la file épuisée ;
  - l'échec d'infrastructure sans score, avant et à la dernière étape autorisée ;
  - l'interruption jamais rejouée.

`tests/test_best_graft_application.py` couvre le contrat de l'application, défaut compris,
jusqu'à la préparation figée.

`tests/test_best_graft_active.py` rejoue le pipeline complet avec les réglages de
l'application : mode actif `full`, `closure_guards`, mémoire active et harnais à 2 tentatives.
Il vérifie `limits.reserved`, les liens de chaque étape, les `evidence_ids`, une idée du
registre atteinte et les compteurs du rapport.

`tests/test_web_best_graft.mjs` vérifie que le formulaire conserve le champ, que les deux vues
le montrent en texte échappé et que la vue par défaut ne change pas.

## Limites

- La remesure appariée allonge chaque étape d'environ une confirmation à deux programmes.
  Avec un temps de recherche fixe, la recherche ferme donc un peu plus tôt quand cette série
  coûte plus que la fenêtre de sélection du témoin. Le gain minimal de 3 % s'applique à chaque
  greffe : une suite de petites améliorations de 1 à 2 % n'est jamais retenue.
- La remesure vérifie la correction avec les entrées de recherche. Les entrées tirées au
  moment de la confirmation restent réservées à la confirmation indépendante du programme
  livré.

- La file est figée au départ et parcourue une seule fois. Un candidat rejeté sur une base
  n'est pas réessayé après un changement de base.
- Le budget d'appels du témoin borne le parcours : avec la limite par défaut de 3 étapes,
  seuls les meilleurs programmes des 3 arbres les plus rapides sont essayés quand N ≥ 4. Une
  idée du registre n'est alors atteinte que si l'un d'eux est déjà dans la lignée de la base.
  Le volet « retest » de l'hypothèse opère donc à peine par défaut, et `mechanism` le montre.
- À décider avant lancement : relever `memory.assembly_rounds` si le retest doit être mesuré.
  La valeur doit être la même dans les deux bras d'une paire, car elle borne aussi le témoin.
- Le seuil utilise des séries non appariées de la recherche, et une série d'un seul
  échantillon n'apporte aucune estimation du bruit. La confirmation indépendante reste
  seule à décider du programme livré.
- La lignée se fonde sur les liens enregistrés et sur les `sources_kept` déclarées par
  Mother, pas sur une analyse du code.
- Le facteur perdu demande un protocole qui publie des configurations par nombre de
  threads, ce que ne fait pas l'exemple matmul.
- K et √P viennent des échantillons de recherche, et le gain retenu de ceux de la
  confirmation : le bruit entre ces deux séries reste dans le facteur.

- **Facteur perdu dans l'application.** Toute mission de l'application mesure le temps mural de sa
  commande (`project_protocol`), sans configurations à 1 et p threads : `assembly_loss` y répond
  `no_thread_configurations`, quels que soient les journaux. Il faut un protocole qui expose ces
  configurations, comme les recherches archivées. `examples/cuda_nbody` donne des latences sans
  threads : même réponse.
- **Récupération.** `view.zip` n'a ni les journaux d'échantillons ni `experiments.json`, qui dépasse
  1 Mio. Il faut les ramener du dossier de campagne, avec le registre. La lecture du registre crée
  ses fichiers `-shm` et `-wal` : elle demande une copie inscriptible.
- **Paire.** `tools/policy_metrics.py` lit le même `assembly_loss` dans les deux bras et donne leur
  rapport apparié. Le moteur doit le définir : le code de `main` ne le fait pas.
- **Grant du raffinement.** Le raffinement protégé du témoin reçoit un grant de diagnostic ; les greffes
  de cette variante n'en ont pas et ne peuvent pas collecter.

## Résultats

### Simulation (palier 1)

Ce sont des projections du simulateur calibré, pas des mesures de Forest. Le rapport au
témoin est une moyenne géométrique avec son intervalle à 95 %, sur 5 profils calibrés et 32
graines par cellule, avec un budget de 80 essais. Le calcul complet et ses limites sont dans le
rapport de l'étude (`docs/ETUDE-POLITIQUES-FORET.md`, branche `etude/politiques-foret`).

| Projet simulé | Rapport au témoin | Facteur perdu, témoin puis variante |
|---|---:|---|
| Noyau dense | ×1,07 [1,03 ; 1,12] | 1,21 puis 1,14 |
| Noyau mathématique | ×1,00 [1,00 ; 1,00] | 1,00 puis 1,01 |
| GPU | ×1,04 [1,02 ; 1,07] | 1,04 puis 1,01 |
| Limité par la mémoire | ×1,01 [1,00 ; 1,02] | 1,03 puis 1,02 |
| Dominé par le lancement | ×1,00 [1,00 ; 1,00] | 1,00 puis 1,00 |
| 40 problèmes inédits | ×1,04 ; 51 gains et 1 perte sur 200 | |

### Tests locaux (palier 2)

Suite complète sous Windows, commit `3a236b04` : 2 134 tests réussis, 4 ignorés. Ruff et les 61 tests web passent. Sous Linux (Python 3.12, GCC 13), 42 tests passent, ceux de la variante et le graphe d'imports. Le seul échec, `test_cli_startup_keeps_mode_stacks_lazy`, vient de l'environnement de test : un sous-processus n'y trouve pas `treequest`. La revue contradictoire a relevé 8 écarts, dont 2 majeurs, tous corrigés.

### Campagnes réelles (palier 3)

Aucune. Les cellules du tableau variante × modèle × projet restent à mesurer. Le protocole,
les mesures et les règles de décision sont préenregistrés dans
`docs/ETUDE-POLITIQUES-VARIANTES.md`, sur la même branche.

## Verdict

**Non concluante.** Aucune campagne réelle n'a eu lieu. Son gain simulé reste sous le seuil de
pertinence de ×1,2 : elle passe après la greffe et les sujets concurrents, à l'étape B, et elle se
juge d'abord sur le facteur perdu à l'assemblage. Le modèle sous-estime les échecs d'assemblage
réels, si bien que seule une campagne peut trancher. À 3 étapes, le retest des idées du registre
opère à peine : il faudra décider de `memory.assembly_rounds` avant l'étape B, avec la même valeur
dans tous les bras de GEMM et de Black–Scholes, qui partagent leur témoin. Le facteur perdu n'existe
que sur ces deux projets, soit 12 paires. Sur les 8 recherches Luna archivées, il va de ×0,46 à ×1,73 :
à l'effet simulé, ces paires resteraient non concluantes dans 85 à 87 % des études. Ce bras est donc à
redécider après l'étape A.
