---
name: catalogue-techniques-hpc
description: Choisir des transformations éprouvées et portables pour accélérer un programme C, C++, OpenMP ou CUDA sans changer son résultat.
---

Ce catalogue propose des familles de transformations. Il ne prescrit aucune
optimisation : partir du diagnostic du programme réel, garder ce qui
s’applique et mesurer chaque choix.

## Exactitude d’abord

- Changent souvent les bits d’un résultat flottant : réassociation
  (`-ffast-math`, `-Ofast`, `-fassociative-math`), réduction parallèle ou
  vectorisée sur des flottants, contraction en FMA, fonctions
  mathématiques d’une autre bibliothèque, ordre des additions modifié par
  le découpage en threads.
- Restent exacts : réordonner des calculs entiers sans débordement,
  additionner des flottants à valeurs entières tant que les sommes restent
  sous 2^53, changer la disposition mémoire.
- Conserver tout le domaine d’entrée et la gestion d’erreur. Un chemin
  rapide pour une structure particulière reste permis seulement si le cas
  général reste correct et optimisé.

## Algorithme

- Chercher d’abord la meilleure classe de complexité connue.
- Supprimer le travail répété : sommes préfixes, mémoïsation, mises à jour
  incrémentales, formules fermées exactes.
- Programmation dynamique : ne garder que les lignes utiles, parcourir par
  anti-diagonales, ou traiter plusieurs cellules dans un mot machine
  (bit-parallélisme) quand l’alphabet ou les valeurs le permettent.
- Graphes et arbres : tableaux contigus (format CSR), parcours itératif,
  file de priorité adaptée aux poids et à la densité.
- Arithmétique entière exacte sur grands nombres : base des chiffres choisie
  pour que les retenues tiennent dans 64 bits.

## Entrées et sorties

- Lire toute l’entrée en un bloc (`read`, `fread`, `mmap`), sans flux
  formatés valeur par valeur.
- Analyser les nombres à la main ; écrire la sortie dans un tampon puis
  en un seul appel.
- Ces coûts deviennent souvent le plancher séquentiel une fois
  l’algorithme corrigé.

## Mémoire et disposition des données

- Tableaux contigus plutôt que vecteurs de vecteurs ou nœuds alloués un à un.
- Structure de tableaux quand une boucle lit peu de champs ; tableau de
  structures quand elle les lit tous.
- Types plus petits quand les valeurs le permettent.
- Blocage des boucles avec des tailles prudentes (jeu de travail de
  quelques centaines de kilo-octets) ou lues à l’exécution, jamais figées
  pour un processeur précis.
- Fusionner les passes, réutiliser les tampons, sortir les allocations des
  boucles.
- Accès irréguliers : préchargement logiciel (`__builtin_prefetch`) à bonne
  distance, regroupement des données par localité.
- Grands tableaux sur plusieurs sockets : initialisation parallèle avec le
  même découpage que le calcul (premier contact).

## Calcul et vectorisation

- Aider le compilateur : `__restrict__`, boucles simples sans appel ni sortie
  anticipée, bornes connues, données alignées.
- Lire les rapports de vectorisation (collecteur `compiler`).
- Plusieurs accumulateurs indépendants pour masquer la latence.
- Diviseur invariant : inverse exact précalculé ou décalage.
- Sélection sans branche ou table quand la branche est imprévisible.
- Les options de compilation sont souvent figées par le contrat. Le source
  peut encore porter des directives : `#pragma GCC unroll`, `#pragma omp simd`
  si OpenMP SIMD est actif, `__builtin_expect`, et des versions par jeu
  d’instructions choisies à l’exécution (`__attribute__((target_clones(...)))`
  ou test `__builtin_cpu_supports`) avec un repli générique. Jamais
  d’intrinsics sans repli : la machine de mesure peut différer.

## Parallélisme CPU (seulement si le contrat l’autorise)

- Une région parallèle pour toutes les phases plutôt qu’une par boucle.
- `schedule(static)` pour un travail régulier, `dynamic` ou `guided` avec un
  bloc suffisant pour un travail irrégulier.
- Nombre de threads jamais codé en dur ; le limiter seulement selon la
  taille du travail.
- Résultats partiels par thread puis une réduction ; pas de compteur
  partagé, d’atomique ou de section critique dans la boucle chaude.
- Faux partage : séparer les données écrites par thread d’au moins 64 octets
  (128 sur certains processeurs).
- Récursion : tâches avec un seuil sous lequel le travail reste séquentiel.

## GPU CUDA

- Garder les données sur le GPU entre les noyaux ; mémoire hôte verrouillée
  et copies asynchrones recouvertes par du calcul sur plusieurs flux.
- Accès coalescés : des threads voisins lisent des adresses voisines.
- Tuiles en mémoire partagée avec un décalage contre les conflits de bancs.
- Assez de parallélisme pour occuper tous les multiprocesseurs ; équilibrer
  registres et occupation (`__launch_bounds__`).
- Éviter la divergence dans un warp ; réductions par échanges intra-warp.
- Fusionner les petits noyaux ou les regrouper dans un graphe CUDA quand le
  coût de lancement domine.
- Mémoire unifiée : précharger vers le GPU avant usage ; les migrations de
  pages coûtent cher.
- Précision réduite ou cœurs tensoriels seulement si le contrat de précision
  l’accepte.

## Portabilité

- Rien de réglé pour une seule machine : ni nombre de threads, ni taille de
  cache, ni liste de cœurs.
- Garder un changement seulement s’il aide sans dégrader les autres cas du
  contrat et les autres tailles d’entrée.
