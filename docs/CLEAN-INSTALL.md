# Démarrer avec un historique vide

Un clone de la branche courante contient le produit, ses exemples, ses tests
et sa documentation. Les campagnes personnelles, registres SQLite, résultats,
journaux, sauvegardes et répertoires de travail sont exclus du contenu publié.
L'historique Git publié a été réécrit deux fois. Le 1er novembre 2026,
`experiments/`, `evidence/` et `artifacts/` ont été retirés de tous les
commits ; leur propriétaire conserve ces dossiers localement.
Le 4 novembre 2026, son identifiant ROMEO et le nom de son dossier personnel
Windows ont été remplacés par `user` dans toutes les versions des fichiers,
puis le dépôt GitHub a été recréé avec `main` et le tag
`archives-forest-20261026` seulement : aucun commit des anciens historiques n'y
est plus accessible, même par son empreinte. Un clone antérieur à cette
recréation doit être remplacé par un nouveau clone, sans `git pull` ni
`git push` depuis l'ancien.

Pour télécharger uniquement la révision actuelle, utiliser le clonage léger :

```text
git clone --depth 1 https://github.com/Gotman08/hpc-forest-r1.git
```

Cette commande récupère le produit courant avec ses exemples et sa
documentation, sans les révisions antérieures.

## Premier lancement

Avec un stockage neuf, les écrans Projet, Mission, Résultats et Historique sont
vides. Aucun projet, dossier préparé ou calcul ancien n’est importé. Le GIF du
README utilise des données synthétiques propres à l’outil de capture ; elles
ne sont jamais chargées dans le stockage de l’application.

Par défaut, Forest utilise `~/.hpc-forest/application`, dans le compte de
l’utilisateur, séparément du code cloné. Une personne installant Forest pour
la première fois obtient donc son propre historique vide.

Un compte qui a déjà utilisé Forest retrouve son stockage existant. Pour créer
un espace distinct, choisir un nouveau dossier :

```powershell
python -m hpc_forest.webapp --data C:/Forest/nouvel-espace
```

Le stockage existant conserve ses projets, missions et résultats. Les
[commandes de maintenance](MIGRATION-0.2.md) permettent de les sauvegarder.
L’ajout d’une ancienne campagne avec `--campaign` reste une action explicite.

## Vérifications

```powershell
python -m pytest tests/test_clean_install.py
```

Ces tests vérifient un stockage neuf et l’isolation entre deux utilisateurs,
ainsi que l’absence de données de calcul suivies dans le checkout Git courant.
Ils n’appellent aucun modèle et ne soumettent aucun job HPC.

Les dossiers `experiments/`, `evidence/`, `artifacts/` et `work/`, ainsi que les
bases SQLite, restent ignorés par Git. Une restauration ou l’import d’un projet
ajoute des données uniquement dans l’espace choisi par son utilisateur.
