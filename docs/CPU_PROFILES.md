# Profils CPU proches d'une cible externe

Un profil de compatibilité utilise le matériel réel de ROMEO avec un contrat
figé. Il ne simule ni les temps d'exécution, ni les caches, ni la bande passante
mémoire d'un autre processeur. Les scores restent propres à la campagne ROMEO.

## Exemple : serveur AMD du Marathon 2021

La [configuration publiée en 2021](http://lspd.mackenzie.br/marathon/21/env.html)
annonce deux EPYC 7513 de 32 cœurs et 512 Go. Les nœuds CPU ROMEO disposent de
deux EPYC 9654 de 96 cœurs. Un point de départ léger est une allocation de
64 cœurs physiques et 32 Gio, en laissant le placement des sockets à SLURM :

```json
{
  "nodes": 1,
  "sockets_per_node": null,
  "cpus_per_task": 64,
  "threads_per_core": 1,
  "required_threads": 64,
  "parallelism": "not_required",
  "mem_gb": 32,
  "cpu_vendor": "AuthenticAMD",
  "cpu_architecture": "x86_64",
  "gcc_version": "14.2.0",
  "omp_proc_bind": "spread",
  "omp_places": "cores",
  "omp_wait_policy": "passive"
}
```

Ce JSON est la valeur de `execution_validation` du contrat de projet. Le
formulaire permet de saisir ces contraintes. `not_required` fixe les ressources
et l'environnement OpenMP sans prétendre que chaque programme utilise 64
threads utiles. La preuve de participation exige `gnu_openmp_required`.

Le champ `target_description` décrit séparément le matériel visé par
l'optimisation : processeur, threads, mémoire et éventuelle variante GPU.
Il est figé dans le contrat et transmis à Mother, à chaque chercheur,
aux intégrations et aux analystes. Dans une configuration CLI, il se place
dans `forest.target_description`. La limite est de 6 000 caractères.
Décrire explicitement les écarts entre cette cible et la machine de mesure.
Ce texte ne réserve aucune ressource et ne remplace pas `execution_validation` ;
les observations matérielles et l'environnement de mesure restent distincts.

La mémoire est demandée par `--mem` et vérifiée dans le plan SLURM ainsi que
dans `SLURM_MEM_PER_NODE` au démarrage. Cette preuve décrit la demande au
scheduler, pas un relevé du cgroup ou une émulation de 512 Go de RAM.
La version de `gcc` et `g++` est vérifiée avant les essais ; une divergence
reste un échec d'infrastructure sans score.

Le connecteur actuel ne demande pas la répartition de l'allocation entre
sockets. `sockets_per_node: null` permet donc une allocation sur un ou deux
sockets, dont la topologie réelle est enregistrée. Mettre `2` rend le contrôle
strict : une allocation sur un seul socket échoue sans score. Le placement
OpenMP `spread` ne crée pas de cœurs sur un socket absent de l'allocation.

## Compilation et protocole

La [cible GCC `znver3`](https://gcc.gnu.org/onlinedocs/gcc-14.2.0/gcc/x86-Options.html)
permet de compiler pour Zen 3. Figer la version du compilateur, son empreinte
Spack et les options dans le protocole de la nouvelle campagne. Une commande
GCC peut inclure `-march=znver3 -mtune=znver3 -fopenmp`. Préserver les options
numériques imposées par le problème, notamment `-ffp-contract=off` lorsqu'il est
requis. Ne pas remplacer ces options par `-march=native` lors de la recherche.

Ce ciblage s'applique au code compilé ; il ne masque pas CPUID et ne transforme
pas les bibliothèques système en bibliothèques Zen 3. Les fonctions avec une
cible spécifique, l'assembleur et la sélection dynamique d'instructions doivent
respecter la cible et être revus avant transfert sur la machine finale.

Le protocole protégé doit vérifier les mêmes sorties à plusieurs nombres de
threads, par exemple 1, 8, 32 et 64, avec une référence séquentielle inchangée.
Le score reste mesuré à un nombre de threads fixe. Les mesures de correction
à d'autres tailles ne sont pas mélangées au score.

Changer de compilateur, de ressources ou de tests crée une nouvelle campagne.
Conserver les anciennes préparations et importer les variantes prometteuses
comme nouveaux candidats ; ne pas transférer leurs scores. Les données,
identifiants et résultats de campagnes personnelles restent hors du dépôt.
