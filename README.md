# DFR — Distributed File Replicator

DFR garde **le même dossier sur plusieurs ordinateurs Linux** (2 à 5), sans serveur central, sans compte en ligne et sans
Internet. On l'installe avec un seul fichier `.deb`, on relie les ordinateurs avec un code à 6 chiffres, on dépose ses fichiers
dans le dossier `~/DFR`.

> **État : version 0.2.0 non publiée, en cours de qualification.** Aucune licence n'est encore choisie
> (voir `LICENSE.TODO-LICENCE`). Lire `docs/rapport-production-readiness.md` avant tout usage sur des données importantes,
> et faire une sauvegarde indépendante : **la réplication n'est pas une sauvegarde**.

## Pour commencer

| Je veux… | Lire |
|---|---|
| installer DFR (sans ligne de commande) | [docs/installation.md](docs/installation.md) |
| utiliser DFR au quotidien | [docs/guide-utilisateur.md](docs/guide-utilisateur.md) |
| relier deux ordinateurs | [docs/appairage.md](docs/appairage.md) |
| comprendre ce qui protège mes fichiers | [docs/securite-des-donnees.md](docs/securite-des-donnees.md) |
| administrer, dépanner | [docs/exploitation.md](docs/exploitation.md) et `man dfr-ctl` |
| connaître l'état réel et les limites | [docs/rapport-production-readiness.md](docs/rapport-production-readiness.md), [docs/qualification.md](docs/qualification.md), [docs/performance.md](docs/performance.md) |

Systèmes visés : Debian 12/13, Ubuntu 22.04/24.04 (seul Ubuntu 24.04 a été essayé en vrai ; voir les documents ci-dessus).

## Architecture en bref

- Démon Python 3.10+ : inotify, index SQLite, réconciliation périodique (`docs/architecture-decisions.md`).
- Transport TLS 1.3 à authentification mutuelle, transfert par blocs, reprise, vérification SHA-256 (`docs/protocole-reseau.md`).
- Cohérence : vecteurs de versions ; en cas de conflit réel, la version perdante est toujours conservée et restaurable.
- Garde-fous : dossier absent/vide, suppressions massives, appareil absent longtemps (`docs/securite-des-donnees.md`).
- Interface web locale en français sur `http://127.0.0.1:8080/` (pas de mot de passe : accessible à la session de la machine).

## Développement

```bash
python3 -m pytest tests/unit -q                         # tests unitaires
DFR_QUALIF=1 python3 -m pytest tests/qualification -v   # vrais démons (voir docs/qualification.md)
scripts/build-deb.sh                                    # construit build/dfr_<version>_all.deb
```

Matrice de distributions (Docker) : [tests/integration/README.md](tests/integration/README.md). CI : `docs/ci-validation.md`.
Journal des changements : [CHANGELOG.md](CHANGELOG.md).

Pour publier une version : fusionner les PR dans l'ordre, puis créer le tag `vMAJOR.MINOR.PATCH` (la CI construit alors la
release). **Le tag `v0.2.0` n'a pas été créé** : c'est une décision du propriétaire.

## Spécification

- [Dossier de référence](docs/DFR%20%E2%80%93%20Dossier%20de%20r%C3%A9f%C3%A9rence%20pour%20l'%C3%A9quipe%20de%20d%C3%A9veloppement.pdf)
- [Décisions d'architecture](docs/architecture-decisions.md), [traçabilité des exigences](docs/exigences-trace.md)
- [Configuration commentée](config/dfr.conf.example)

## Licence

À définir par le propriétaire avant toute publication : voir `LICENSE.TODO-LICENCE` et `packaging/debian/copyright`.
Les polices Manrope et DotGothic16 sont sous SIL Open Font License 1.1.
