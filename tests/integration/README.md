# Qualification sur 4 distributions (chantier C7)

Ce dossier lance la suite `tests/qualification/` (vrais démons `dfr`, TLS 1.3, appairage par code) dans un conteneur
par distribution : Debian 12, Debian 13, Ubuntu 22.04, Ubuntu 24.04, **avec le paquet `.deb` installé**.

```bash
scripts/build-deb.sh
bash tests/integration/run-matrix.sh              # les 4 distributions
bash tests/integration/run-matrix.sh debian:12    # une seule
```

Les conteneurs sont lancés en `--privileged` : certains scénarios montent un `tmpfs` (disque plein, racine démontée) et
réduisent `fs.inotify.max_queued_events`. **Ne lancez ceci que sur un hôte jetable.**

Dans GitHub Actions : *Actions → DFR CI/CD → Run workflow*, cocher « qualification » (et « full_load » pour les
10 000 fichiers).

## État de vérification

Ces scripts (`Dockerfile`, `run-matrix.sh`, job `qualification`) n'ont **jamais été exécutés** : l'environnement de
travail n'a pas de démon Docker. Seule la suite `tests/qualification/` a été lancée, directement sur Ubuntu 24.04. Voir
`docs/qualification.md` pour le détail scénario par scénario.

Les anciens scripts de ce dossier (SSH + rsync) ont été supprimés : ils ciblaient le transport de la v0.1.0.
