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
contrôleur importe pour valider sa configuration (version 4.26.0 dans les
verrous). Le chemin par défaut désigne un environnement daté du 15 octobre 2026,
antérieur à cette dépendance : vérifier sa présence dans un job court sur un
nœud de calcul, ou en désigner un autre.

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
