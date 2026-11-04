# Préparer un programme CUDA

Ces scripts illustrent la préparation d’une nouvelle campagne CUDA à partir
de sources fournies par l’utilisateur. Ils contiennent le code de préparation
et de vérification ; les résultats et journaux de calcul restent locaux.

Exemple de préparation, dans un dossier neuf :

```powershell
$env:HPC_FOREST_ROMEO_USER = "VOTRE_IDENTIFIANT_ROMEO"
python examples/cuda_nbody/prepare_memory.py --source C:/chemin/nbody_naive.cu --output C:/chemin/nouvelle-campagne --wall-seconds 1800
```

Remplacer la valeur par votre identifiant ROMEO en minuscules (la valeur
d’exemple est refusée). Les dossiers distants sont placés sous
`/scratch_p/<identifiant>` ; l’identifiant vient de `HPC_FOREST_ROMEO_USER` ou de
l’option `--romeo-user`. Le job utilise un Python ROMEO déjà installé avec les
dépendances de Forest : par défaut
`/scratch_p/<identifiant>/hpc-forest-localmodels-20261015-r1/venv-r3/bin/python`,
modifiable avec `--remote-python`. Ce Python doit contenir `jsonschema`, que le
contrôleur importe pour valider sa configuration : sans lui, le pilote s’arrête
avant toute mesure. [Compléter le runtime ROMEO](#compléter-le-runtime-romeo)
décrit son ajout à l’environnement par défaut.

`preparation.json` décrit les empreintes des entrées, les ressources proposées
et les paramètres du futur lancement. Le modèle et l’effort sont figés dans
cette préparation ; la politique de recherche reste TreeQuest AB-MCTS-A.

La soumission et le relais nécessitent ensuite le compte, le profil et
l’autorisation explicite de l’utilisateur. Les sources, les tests, la cible
et le protocole doivent être définis avant toute mesure. Un changement de
contrat exige une nouvelle campagne.

Le [guide de l’application](../../docs/APPLICATION.md) décrit les prérequis
des profils CPU et GPU. L’[architecture](../../docs/ARCHITECTURE.md) présente
la séparation entre exploration, preuves, intégration et confirmation.

## Compléter le runtime ROMEO

L’environnement par défaut date du 15 octobre 2026, d’avant l’import de
`jsonschema` par le contrôleur. Son `lib/python3.12/site-packages`, relevé le
4 novembre 2026, montre un Python 3.12.5 de Spack pour aarch64, isolé des
paquets du système, avec `treequest` 0.3.2, `numpy` et `scipy`. Il n’a aucune
des six distributions à ajouter, aux versions de
`requirements-linux-py312.lock` :

- `jsonschema` 4.26.0 ;
- `jsonschema-specifications` 2025.9.1 ;
- `referencing` 0.37.0 ;
- `rpds-py` 2026.9.1, seule extension compilée, publiée en roue `manylinux`
  aarch64 pour CPython 3.12 ;
- `attrs` 26.1.0 ;
- `typing-extensions` 4.16.0, exigée par `referencing` avant Python 3.13.

L’ajout crée environ 150 fichiers et 35 dossiers, moins de 3 Mo, et ne modifie
aucun paquet déjà installé. Il se fait dans un job sur un nœud `armgpu` : ce
Python aarch64 ne s’exécute pas sur le nœud de login x86_64, où rien n’est
compilé ni installé.

1. Sur le login, lire la ligne `scratch` du bloc « File Limits » de
   `mmlsquota --block-size auto gpfs`. À la limite hard, ou au-delà du quota
   soft après ses 7 jours de grâce, toute écriture sous `/scratch_p` échoue
   avec « Disk quota exceeded », même avec de l’espace libre. La campagne
   écrit ensuite dans le même espace.
2. Remplacer `<projet>` par votre projet ROMEO, puis soumettre ce script avec
   `sbatch` :

   ```bash
   #!/usr/bin/env bash
   #SBATCH --account=<projet>
   #SBATCH --job-name=forest-cuda-runtime
   #SBATCH --partition=instant
   #SBATCH --constraint=armgpu
   #SBATCH --time=00:15:00
   #SBATCH --mem=4G
   #SBATCH --cpus-per-task=1
   set -euo pipefail
   romeo_load_armgpu_env
   VENV="/scratch_p/$USER/hpc-forest-localmodels-20261015-r1/venv-r3"
   test "$(uname -m)" = aarch64
   # Arrêt avant pip si le quota refuse un nouveau fichier.
   touch "$VENV/.forest-quota-test"
   rm "$VENV/.forest-quota-test"
   "$VENV/bin/python" -m pip install --no-cache-dir --no-compile --only-binary=:all: \
     jsonschema==4.26.0 jsonschema-specifications==2025.9.1 referencing==0.37.0 \
     rpds-py==2026.9.1 attrs==26.1.0 typing-extensions==4.16.0
   "$VENV/bin/python" -c 'import jsonschema; jsonschema.Draft202012Validator.check_schema({"type": "object"}); print("jsonschema OK")'
   ```

3. Le journal du job doit se terminer par `jsonschema OK`. Si le test
   d’écriture échoue, libérer des fichiers sous `/scratch_p/<identifiant>`
   avant de relancer le job.

`--only-binary=:all:` interdit toute compilation depuis les sources,
`--no-cache-dir` n’écrit aucun cache pip dans le répertoire personnel et
`--no-compile` n’ajoute aucun fichier `.pyc`, que le job de campagne n’écrit
pas non plus (`PYTHONDONTWRITEBYTECODE=1`). Pour un autre environnement,
adapter `VENV` et passer son interpréteur à `--remote-python`.
