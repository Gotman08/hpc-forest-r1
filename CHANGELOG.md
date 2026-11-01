# Changements

## À venir

- Protocole d'évaluation 2 pour les nouvelles campagnes : fautes du candidat
  notées 0 et distinguées des pannes, disjoncteur à 3 pannes consécutives,
  sorties chronométrées vérifiées, médiane et borne bootstrap après une
  remesure entrelacée, compilations dans le calme, binaire compilé depuis le
  commit et confirmation sans réponses stockées. Les campagnes existantes
  gardent le protocole 1. Voir [l'architecture](docs/ARCHITECTURE.md).
- Checkout public limité au produit, à ses exemples et à sa documentation ;
  campagnes, résultats et journaux conservés localement et ignorés par Git.
- Licence MIT pour le code propre de Forest (fichier `LICENSE` et métadonnées
  du paquet).
- Outils de test ROMEO et exemple CUDA sans identifiant personnel codé en dur :
  le compte vient de `HPC_FOREST_ROMEO_USER` (outils : à défaut, utilisateur du
  job SLURM ; exemple CUDA : option `--romeo-user`, et `--remote-python` pour son
  interpréteur ROMEO). La variable sert aussi à relancer le worker d'un test déjà
  préparé. Commande `hpc-forest-r1` corrigée dans l'exemple matmul et dans le
  message d'erreur Codex.
- Historique Git réécrit le 1er novembre 2026 : `experiments/`, `evidence/` et
  `artifacts/` retirés de tous les commits publiés. Les clones antérieurs doivent
  être remplacés par un nouveau clone, sans `git pull` ni push depuis l'ancien.
- Démarrage sans données préchargées vérifié et clonage léger documenté.
- Démonstration GIF du produit et guides de contribution et de distribution.
- Thème sombre par défaut, bouton clair/sombre disponible sur tous les écrans
  et choix mémorisé dans le navigateur sans interrompre les saisies.
- Palette sombre anthracite et textes blanc cassé ; contraste renforcé des
  durées des arbres sur des étiquettes noires dans les deux thèmes.
- En-tête allégé, durées lisibles dans les arbres denses, graphiques de résultat,
  pagination de l’historique et séparation des modèles et efforts dans les paramètres.

## 0.2.0 — 28 octobre 2026

- Conseiller TabPFN retiré du paquet, des admissions, de l'instrumentation et des
  contrôles ; archives historiques préservées.
- Migration explicite vers une nouvelle configuration ou un nouveau projet.
- Recherche, mémoire de preuves et primitives de stockage regroupées.
- Écritures atomiques, mises à jour transactionnelles, transitions conditionnelles
  et verrous d'instance/lancement.
- Sauvegarde vérifiée, restauration dans un nouveau dossier et quarantaine des
  missions inachevées restaurées.
- Arrêt avec drainage et confirmation ; réconciliation explicite du suivi.
- Construction propre de wheel/sdist, inventaire de dépendances, CI et documentation.

Les performances publiées avant cette version restent celles de leurs moteurs
figés. Cette version ne revendique aucun nouveau gain expérimental.
