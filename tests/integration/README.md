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

## Contrôles du paquet et de systemd

* `package_checks.sh` (scénarios 10 et 14) : mise à jour du paquet (configuration locale, état TLS, fichiers de l'utilisateur
  conservés ; retrait puis purge sans jamais supprimer le dossier partagé) et droits du groupe `dfr` (membre : écrit ; hors
  groupe : lit mais n'écrit pas, ne lit pas l'état interne).
  `docker run --rm --privileged -v $PWD/tests/integration/package_checks.sh:/pc.sh:ro -v $PWD/build/dfr_0.2.0_all.deb:/dfr.deb:ro IMAGE bash /pc.sh /dfr.deb`
* `systemd_checks.sh` (scénario 9) : relance après `kill -9` répétés, interface web réellement servie sous systemd.
  `docker run -d --name sd --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock IMAGE_SYSTEMD`
  puis `docker cp tests/integration/systemd_checks.sh sd:/sc.sh && docker exec sd bash /sc.sh` (image : `Dockerfile.systemd`).
* `journey_two_machines.sh` + `journey.mjs` (scénario 13) : deux conteneurs avec systemd, appairage par code dans l'interface
  (Playwright, lancé sur l'hôte dans l'espace réseau de chaque conteneur par `nsenter`), fichier A→B, B→A, suppression.
  `NODE_PATH=<node global + playwright + axe-core> bash tests/integration/journey_two_machines.sh IMAGE_SYSTEMD SORTIE_DIR`
* `Dockerfile.proxy` : variante pour un hôte dont la sortie passe par un proxy HTTPS (contexte : `tests/`, `dfr.deb`, `ca-bundle.crt`).

## État de vérification (2026-12-17)

Exécutés pour la première fois dans l'environnement de travail (un démon Docker y a pu être lancé à la main) :
Ubuntu 24.04 et 22.04 — suite `tests/qualification/` complète (17 tests), `package_checks.sh` (19 contrôles chacun),
`systemd_checks.sh` sur Ubuntu 24.04 (11 contrôles), `journey_two_machines.sh` (scénario 13, un essai, 6 contrôles). **Debian 12 et 13 : non vérifié** — le proxy de l'environnement ne
laisse pas passer `deb.debian.org`, l'image ne peut pas installer ses dépendances. Voir `docs/qualification.md`.

Les anciens scripts de ce dossier (SSH + rsync) ont été supprimés : ils ciblaient le transport de la v0.1.0.
