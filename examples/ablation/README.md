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

## Deux études

| Fichier | Modèle | Durée de recherche | Missions simultanées |
|---|---|---:|---:|
| `spec.json` | GPT-6 Luna, effort max | 30 min | 6 |
| `spec-deepseek.json` | DeepSeek V4.1 Flash via dsh-romeo, effort max | 60 min | 15 |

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

## Limites

- Cinq paires par tâche : un intervalle bootstrap à percentiles est trop étroit avec si peu
  de paires. Le test exact ne suppose aucune loi.
- La graine TreeQuest change entre répétitions. La variation dominante vient du modèle.
- Le résultat vaut pour ces trois tâches, ce modèle, cet effort et cette durée.
- N-Body CUDA est exclu : le parcours GPU de l'application n'est pas validé.
