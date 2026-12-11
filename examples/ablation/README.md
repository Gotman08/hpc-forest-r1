# Ablation : AB-MCTS face aux témoins

Question : à budget égal, la politique AB-MCTS-A fait-elle pousser des arbres qui livrent un
programme plus rapide qu'un échantillonnage répété ou qu'un raffinement séquentiel ?
Les deux témoins existent dans `search/policy.py` et `search/baselines.py`. Aucune expérience
ne les avait comparés à AB-MCTS-A.

## Plan

- Unité : une mission ordinaire de l'application. Mother planifie N sujets, N arbres
  cherchent, les meilleurs programmes sont assemblés, le vainqueur est confirmé.
  Seule la politique de chaque arbre change entre les bras.
- Bras : `ab-mcts-a` (gaussien, référence), `repeated-sampling`, `sequential-refinement`.
- Tâches : `byte_distance` et `graph_distances` (programmes de blind-generalization-20261028,
  tests publics seulement) et `matmul` (produit de matrices naïf, un cœur, n = 768).
- Répétitions : 5 graines TreeQuest, 23, 1009, 2027, 3061 et 4093. Un bloc réunit les trois
  bras d'une tâche avec la même graine.
- Lancement : un tableau SLURM, une tâche par mission dans l'ordre du plan. Au plus
  `blocks_per_wave` × 3 missions tournent en même temps. Les trois bras d'un bloc se suivent
  dans le tableau, donc ils démarrent ensemble et partagent la même charge de la gateway.
  L'ordre des tâches tourne d'une répétition à l'autre, l'ordre des bras d'un bloc à l'autre.
- Mesure : accélération confirmée = temps de la référence / temps du programme retenu, lue
  dans le reçu de confirmation vérifié du registre (`reliability.read_campaign`).
- Analyse préenregistrée (`PREREGISTRATION` dans `src/hpc_forest/webapp/ablation.py`) :
  rapport des moyennes géométriques par paire de bras, intervalle bootstrap à 95 % (paires
  rééchantillonnées dans chaque tâche), test apparié exact de changement de signe.
  Un verdict exige les deux : l'intervalle exclut 1 et p < 0,05. Amendement du 7 décembre,
  après le pilote v2 annulé : avec une seule paire par tâche, le bootstrap se réduisait à
  l'estimation ponctuelle et tranchait avec p = 1.
  Une panne garde un score absent. Une analyse de sensibilité compte une recherche absente
  comme une recherche sans gain.

## Études

| Fichier | Modèle | Tâches | Durée de recherche | Missions simultanées |
|---|---|---|---:|---:|
| `spec.json` | GPT-6 Luna, effort max | `cases/` | 30 min | 6 |
| `spec-deepseek.json` | DeepSeek V4.1 Flash via dsh-romeo, effort max | `cases/` | 60 min | 15 |
| `spec-v5-deepseek.json` | DeepSeek V4.1 Flash via dsh-romeo, effort max | `cases-v5/` | 90 min | 15 |
| `spec-melanges-ergo-deepseek.json` | DeepSeek et Ergo selon le bras | `cases-v5/` | 60 min | 12 |

Les études ne se mélangent pas : tâches, budget ou moteur diffèrent. La v5 remplace les tâches
de la v4, dont les entrées étaient trop petites (section suivante).

Le 7 décembre 2026, la connexion ChatGPT de Codex sur ROMEO avait expiré. L'étude DeepSeek
tourne sur une gateway RomeoLLM déjà allouée et mesure la même question avec un autre modèle.

Pourquoi 60 min. Le pilote DeepSeek à 20 min (v2, annulé) a montré une étude sans objet. Dans
les 16 registres qui ont atteint la recherche, chaque arbre a reçu un seul essai, toujours
depuis la racine. Sous la charge de 12 missions, la Mère a pris de 677 à 1 208 s avant le
premier essai d'arbre (médiane 993 s, pour 1 200 s de budget). Son enquête a consommé de 0,29
à 6,1 M de tokens (médiane 1,5 M). Un premier essai durait 322 s en médiane. Un deuxième essai
n'est admis que si le temps restant couvre la réserve d'assemblage et de confirmation (438 à
482 s) plus l'essai estimé (150 à 930 s). Lu dans le premier refus de chaque mission, le budget
d'un deuxième essai allait de 24,2 à 39,1 min (médiane 33 min, 15 missions). Or le premier pas
des trois politiques est le même : générer un enfant de la racine. Elles ne diffèrent qu'à
partir du deuxième essai d'un arbre. À 60 min, il reste environ 40 min de recherche, soit
plusieurs essais par arbre avec 3 essais simultanés par mission. Le rapport mesure, mission par mission, le temps de la Mère et le
budget minimal d'un deuxième essai. L'étude Luna à 30 min peut tomber dans le même cas : lire
le tableau « Les politiques ont-elles agi ? » avant le verdict.

## Étude v5 : des tâches au-dessus du plancher

Un programme optimisé sur les entrées v4 passait l'essentiel de son temps à lancer son
processus. Toutes les politiques butaient alors sur le même plafond, qui venait de la tâche.
La commande `hpc-forest-r1 plancher` mesure ce plancher : un programme vide lancé par la même
commande de mesure. Une tâche utile laisse une grande marge entre sa référence et ce plancher,
et encore une marge nette entre un bon programme et ce plancher.

Ce qui change dans `cases-v5/` :

- `byte_distance` et `graph_distances` : contrat, programme et tests publics identiques à la
  v4. Seule l'entrée de mesure grandit, jusqu'aux limites du contrat : 64 cas, chaînes de
  3 584 à 4 096 octets, graphes de 2 048 sommets et 6 144 à 10 240 arcs.
  `tools/make_inputs_v5.py` les écrit, graine 20261207, sans dépendance. Les modèles ne voient
  pas ce générateur. Empreintes SHA-256 :
  `byte_distance/data/benchmark.bin` 83e0cb02…545d8c (493 479 octets),
  `graph_distances/data/benchmark.bin` f10f1520…a01a38 (6 225 544 octets).
- `matmul` : nouveau contrat. Les matrices v4 étaient périodiques et la somme de contrôle
  linéaire, donc un programme pouvait la calculer en O(n²) sans faire le produit. En v5, A et B
  viennent d'un hachage 32 bits de l'indice et la somme de contrôle porte sur C², qui exige le
  produit entier. Mesure : `./solution 1200 12345`.

Plancher vérifié sur ROMEO (job 852284, nœud x64cpu, médiane de 11 tours) :

| Tâche | Référence | Plancher | Plafond si le calcul devenait gratuit |
|---|---:|---:|---:|
| `byte_distance` | 2,94 s | 2,53 ms | x1 163 |
| `graph_distances` | 0,32 s | 2,39 ms | x134,5 |
| `matmul` | 1,44 s | 2,74 ms | x526 |

Un produit par blocs AVX2 sur un cœur (`tools/floor-candidates/matmul_blocked.c`) descend à
0,22 s et reste 80 fois au-dessus du plancher.

Budget de 90 min. Un arbre ne reçoit un deuxième essai que si le temps restant couvre la Mère,
la réserve d'assemblage et de confirmation, puis l'essai estimé. À 60 min, ce seuil dépassait
le budget pour certaines missions : elles ne pouvaient que s'élargir. À 90 min, la profondeur
reste possible même avec une Mère lente.

Skills de projet : aucun, pour les trois politiques. Une mission lancée par l'application ne
pose pas `config.skills`, comme en v4. Le moteur est le commit épinglé par `remote-pipeline`.

## Étude des mélanges de modèles

Question : Mother doit-elle tourner sur un modèle plus fort que les arbres ? Un bras peut
fixer `model` et `reasoning_effort` (Mother, sa critique, les analystes, l'assemblage final)
et `generator_pool` (les modèles des arbres). Sans ces clés, le bras garde le modèle de
l'étude et aucun mélange.

`spec-melanges-ergo-deepseek.json` croise deux facteurs, avec AB-MCTS-A gaussien partout :

| Bras | Mother | Arbres |
|---|---|---|
| `mere-ds-arbres-ds` (référence) | DeepSeek V4.1 Flash, max | DeepSeek V4.1 Flash, max |
| `mere-ergo-arbres-ds` | Amazon Ergo, max | DeepSeek V4.1 Flash, max |
| `mere-ergo-arbres-ergo` | Amazon Ergo, max | Amazon Ergo, max |
| `mere-ds-arbres-ergo` | DeepSeek V4.1 Flash, max | Amazon Ergo, max |

Tâches v5, 60 min, graines 23 et 1009 : 24 missions, deux vagues de 12. Les deux modèles
passent par la même passerelle dsh-romeo. Le lancement refuse une mission si la passerelle
ne sert pas chacun de ses modèles. Avec deux répétitions par tâche, l'étude décrit un
comportement. Elle ne tranche pas : des missions identiques varient déjà de x12,8 à x16,5.

## Commandes

Geler les 45 missions, sans soumission :

```bash
python -m hpc_forest.webapp.ablation freeze examples/ablation/spec.json \
    --work ablation-work --connection romeo-public.json
```

`romeo-public.json` contient seulement des chemins ROMEO : `base_dir`, `codex_home`,
`profiles.cpu` (`python`, `codex`, `architecture`, `spack_packages`) et, pour DeepSeek,
`dsh_romeo` (`base_url`, `api_key_file`). Le gel écrit :

- `upload/` : un paquet `forest-app-<mission>.zip` par mission, `runs/<mission>.sh` (la
  commande exacte que l'application soumettrait) et `plan.json` ;
- `transfers.json` : chaque fichier et son empreinte, vers `<base_dir>/<nom de l'étude>/` ;
- `pipeline.json` : l'étape `missions` (tableau SLURM), puis l'étape `analyse`.

Ensuite, envoyer `upload/` vers `<base_dir>/<nom de l'étude>/`, puis préparer et soumettre
`pipeline.json` avec `job_pipeline_prepare` et `job_pipeline_submit` du connecteur ROMEO.

Sans transfert depuis le PC, un seul pipeline fait tout sur ROMEO :

```bash
python -m hpc_forest.webapp.ablation remote-pipeline examples/ablation/spec-deepseek.json \
    --connection romeo-public.json --commit <SHA complet> --output pipeline.json
```

La v5 se lance de la même façon avec `examples/ablation/spec-v5-deepseek.json`.

Il a trois étapes. `freeze` télécharge le commit épinglé depuis GitHub, gèle les missions
sur place (`freeze --in-place`) et écrit `runs/<mission>.sh`. `missions` démarre seulement si
ce gel réussit. `analyse` attend la fin de toutes les tâches, quel que soit leur résultat.
L'outil ROMEO refuse un pipeline de plus de 32 étapes : le tableau tient en une seule.
L'étape `analyse` écrit `results/runs.json`, `results/analysis.json` et `results/RESULTATS.md`
dans le dossier de l'étude. Sur une copie locale des dossiers `forest-app-*` :

```bash
python -m hpc_forest.webapp.ablation collect ablation-work/upload/plan.json \
    --output resultats --runs-root copie-des-missions
python -m hpc_forest.webapp.ablation report resultats/runs.json --output resultats
```

## Coût estimé

Les recherches de 20 min de blind-generalization ont occupé leur job de 14 à 17 min, sur 2 cœurs.

- Étude Luna : 45 jobs de 2 cœurs, limite 60 min chacun. Au plus 90 cœur·h réservés,
  environ 40 cœur·h consommés. Durée murale de 4 à 8 h. Tokens non mesurés par le registre.
- Étude DeepSeek : 45 jobs de 2 cœurs, limite 1 h 30 chacun (partition `short`). Au plus
  135 cœur·h réservés, environ 110 cœur·h consommés. Trois vagues de 15 missions d'environ
  75 min : durée murale d'environ 4 h. Les GPU de la gateway sont partagés avec les autres
  travaux et doivent tenir toute l'étude.
- Étude v5 : 45 jobs de 2 cœurs, limite 2 h chacun (partition `short`). Au plus 180 cœur·h
  réservés, environ 150 cœur·h consommés. Trois vagues de 15 missions d'environ 100 min :
  durée murale d'environ 5 h. Deux instances DeepSeek derrière la même gateway, soit 16 GPU
  pendant l'étude.

## Limites

- Cinq paires par tâche : un intervalle bootstrap à percentiles est trop étroit avec si peu
  de paires. Le test exact ne suppose aucune loi.
- La graine TreeQuest change entre répétitions. La variation dominante vient du modèle.
- Le résultat vaut pour ces trois tâches, ce modèle, cet effort et cette durée.
- Les missions tournent sans skill de projet. Le résultat ne dit rien des skills.
- N-Body CUDA est exclu : le parcours GPU de l'application n'est pas validé.

## Étude recherche web (décembre 2026)

Question : l'outil `hpc_web` (recherche web de Mother et des générateurs, PR 17) livre-t-il des
programmes plus rapides à budget égal ? Spécification `spec-recherche-web-deepseek.json` :
deux bras identiques (AB-MCTS-A gaussien, DeepSeek V4.1 Flash max, Mother complète, 60 min)
sauf `web_research` (vrai pour `web`, la référence ; faux pour `sans-web`). Trois tâches neuves,
cinq graines, 30 missions, 16 à la fois.

Tâches `cases-web/`, choisies hors des jeux déjà utilisés (v4/v5 : byte_distance,
graph_distances, matmul ; v6 : heat2d, ising2d, nbody), avec des techniques connues que le web
documente :

- `crible` (C++, entrée binaire) : nombres premiers d'intervalles jusqu'à 10^12, avec écart
  maximal et somme. Référence : crible d'Ératosthène sur tout l'intervalle. Pistes : impairs
  seuls, segments en cache, roue, pré-crible, crible à seaux.
- `kepler` (C, arguments) : équation de Kepler et anomalie vraie pour 8 millions d'orbites.
  Référence : Newton depuis pi. Pistes : meilleur départ, Halley, sinus et cosinus vectorisés.
- `tanimoto` (C++, arguments) : k plus proches voisins par similarité de Tanimoto sur des
  empreintes de 2048 bits. Référence : comptage de bits par table et tri complet. Pistes :
  popcount matériel ou vectoriel, comptes précalculés, sélection partielle, bornes d'élagage.

Les tests comparent à un oracle Python indépendant. `tools/make_inputs_web.py` écrit l'entrée
et les tests publics de crible. `tools/plancher_web.py` mesure sur ROMEO le plancher de
lancement, les références et des témoins plus rapides (`tools/floor-candidates-web/`) : il sort
en erreur si une tâche manque de marge, et l'étude ne part pas.

Relevé par mission (`collect`) : outil lié ou non, accès par action, erreurs, requêtes de
modèle qui l'ont utilisé, URL lues puis citées. Une mission du bras `sans-web` qui a lié ou
utilisé l'outil est hors protocole, comme une mission `web` sans l'outil.
