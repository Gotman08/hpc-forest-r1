---
name: diagnostiquer-goulots
description: Estimer le gain encore possible, localiser le temps et classer le goulot d’un programme C, C++, OpenMP ou CUDA avant de choisir une transformation.
---

Suivre cet ordre. Chaque étape peut rendre les suivantes inutiles.

1. Plafond de gain. Le temps mesuré réunit des coûts fixes (lancement du
   processus et de l’interpréteur de commande, chargement des bibliothèques,
   initialisation, lecture de l’entrée, écriture de la sortie) et le calcul.
   Comparer le temps du programme à celui d’un programme vide lancé par la
   même commande. Quand l’écart ne vaut plus que quelques millisecondes,
   le gain restant est borné : le dire et ne pas poursuivre de
   micro-optimisations. Une partie non accélérée de fraction s borne
   l’accélération totale à 1/s (Amdahl).
2. Classe de complexité. Nommer le problème réellement calculé et comparer
   la complexité du code à celle du meilleur algorithme connu pour ce
   problème et ces tailles d’entrée. Un changement de classe dépasse tout
   réglage. Vérifier la littérature ou la documentation quand la classe
   optimale est incertaine.
3. Localisation. Mesurer avant de modifier : profil par fonction et par
   boucle (perf-record, maqao-lprof, hpctoolkit), compteurs (perf-stat),
   frise CPU/GPU (nsys) puis métriques par noyau (ncu). Un profil d’une
   exécution de moins d’une seconde contient peu d’échantillons : le lire
   avec prudence.
4. Classe de goulot. En déduire une cause générale, valable sur toute
   machine : attente mémoire, chaîne de dépendances, code non vectorisé,
   branches imprévisibles, coût fixe, déséquilibre ou partie séquentielle.
   Un détail propre à un processeur (port saturé, taille d’un cache précis)
   sert à lire le profil, pas à régler le code.
5. Une transformation à la fois. Vérifier la sortie, mesurer, comparer au
   bruit. Un gain inférieur à la dispersion mesurée n’est pas un gain.

## Lire les compteurs d’un processeur

Les seuils sont indicatifs et se recoupent avec le profil et le code :

| Observation | Cause probable | Familles de correctifs |
|---|---|---|
| Instructions par cycle < 1, défauts L1 > 20 pour mille instructions | accès dispersés, données trop grandes | parcours contigu, permutation de boucles, structure de tableaux, types plus petits, blocage |
| Débit mémoire proche du plafond, temps qui ne baisse plus avec les threads | bande passante saturée | moins de passes (fusion), recalculer plutôt que relire, types plus petits |
| Accès indirects (listes, arbres, graphes), faible débit d’instructions | latence sans recouvrement | tableaux plats, regroupement par localité, préchargement logiciel |
| Débit d’instructions élevé mais lent | trop d’instructions | meilleur algorithme, vectorisation, calcul hors boucle |
| Instructions scalaires dominantes dans la boucle chaude | vectorisation manquée | lever l’aliasing, simplifier la boucle, structure de tableaux, rapport du compilateur |
| Réduction ou récurrence dans la boucle chaude | chaîne de dépendances | plusieurs accumulateurs indépendants, casser la récurrence |
| Division, racine ou modulo dans la boucle | unité lente | inverse précalculé exact, décalage, sortie de boucle |
| Plus de 2 à 5 % de branches mal prédites | branches dépendant des données | sélection sans branche, table, tri préalable des données |
| Allocation ou libération dans le profil | gestion mémoire dans la boucle | préallocation, réutilisation, arène |
| Lecture ou écriture d’entrée en tête du profil | entrées-sorties | lecture en bloc, analyse manuelle, écriture en un bloc |

## Lire un passage à l’échelle en threads

- Mesurer le temps pour 1, 2, 4… threads jusqu’aux cœurs disponibles.
- Efficacité qui chute tôt : partie séquentielle, souvent la lecture ou
  l’écriture. Rapport de Karp-Flatt e = (1/S − 1/p) / (1 − 1/p) : constant
  pour une fraction séquentielle, croissant pour un surcoût qui grandit
  avec p.
- Débit mémoire plat alors que le temps stagne : borné par la mémoire.
- Temps système ou défauts de page qui montent : allocation et premier
  contact, à faire en parallèle avec le découpage du calcul.
- Moins de cœurs utilisés que de threads, ou bibliothèque OpenMP en tête :
  attente aux barrières, déséquilibre.
- Les compteurs moyennés sur tous les threads masquent un thread principal
  séquentiel : profiler aussi à un thread.

## Lire un profil GPU

- Frise d’abord : copies hôte-GPU, synchronisations, intervalles entre
  noyaux, part du temps passée côté processeur.
- Puis par noyau : débit mémoire rapporté au maximum, occupation atteinte,
  raisons d’attente des warps (attente mémoire, barrière, divergence),
  accès non coalescés (secteurs par requête), conflits de bancs en mémoire
  partagée.
- Beaucoup de petits noyaux : le coût de lancement domine.

## Pièges

- Mesure froide (cache de pages, premier contact) prise pour un goulot.
- Bruit de mesure pris pour un gain : comparer à la dispersion.
- Microbenchmark que le compilateur a supprimé : valider sur le vrai programme.
- Conclusion tirée d’un seul compteur : croiser compteurs, profil et code.
