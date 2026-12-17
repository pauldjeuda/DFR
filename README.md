# DFR — Distributed File Replicator

DFR réplique un répertoire entre 2 à 5 nœuds Debian 12 en maillage, sans serveur central. Le projet fournit le démon, les commandes de pair, le tableau de bord web local, les unités systemd et les sources du paquet `.deb`.

## Architecture

- Démon Python 3.10+ : inotify récursif via libc, file d'événements avec debounce, index SQLite et réconciliation périodique.
- Transport : TLS 1.3 à authentification mutuelle (certificat par nœud, identité = empreinte SHA-256), transfert différentiel par blocs, reprise et vérification SHA-256 ; voir `docs/protocole-reseau.md`.
- Cohérence : tombstones, corbeille, copies de conflits, règle LWW sur mtime et départage déterministe par identifiant de nœud.
- Contrôle : socket Unix JSON local, `dfr-ctl`, API Flask et interface française.
- Web : écoute locale uniquement par défaut sur `127.0.0.1:8080`.

## Construire le paquet Debian

Sur Debian 12, installer les outils de construction puis générer le paquet :

```sh
sudo apt-get update
sudo apt-get install -y debhelper dh-python python3-all python3-flask python3-cryptography gunicorn
scripts/build-deb.sh
```

Le `.deb` est créé dans `build/`. **Installation (double-clic sur le fichier, ou en ligne de commande)** :

```sh
sudo apt install ./build/dfr_0.1.0_all.deb
```

Aucune autre étape : le paquet crée le compte système `dfr` (sans connexion possible), la configuration (`/etc/dfr/dfr.conf`,
conservée aux mises à jour), le dossier partagé `/srv/dfr/data` (droits `2775`, groupe `dfr`), démarre et active les services
(redémarrage automatique en cas d'arrêt) et ajoute les comptes humains au groupe `dfr`. Chaque personne retrouve
l'application **DFR** dans le menu des applications (elle crée le raccourci `~/DFR`, puis ouvre l'interface sur
`http://127.0.0.1:8080/`, jamais accessible depuis le réseau). Une session déjà ouverte doit être fermée puis rouverte une
fois pour que l'appartenance au groupe `dfr` soit prise en compte ; l'application l'explique en français. Les notifications
(`dfr-notify`) démarrent avec la session. Appairage entre ordinateurs : `docs/protocole-reseau.md` (code à 6 chiffres).
La désinstallation avec purge **ne supprime jamais** `/srv/dfr/data`.

Avant le premier démarrage, faites une sauvegarde indépendante des répertoires concernés : la réplication propage les suppressions. Synchronisez les horloges avec chrony. Vérifiez que le compte `dfr` possède la racine et que les pairs utilisent la même racine, par exemple `/srv/dfr/data`. Pour les grandes arborescences, réglez `fs.inotify.max_user_watches` à au moins `524288` (par exemple `sudo sysctl -w fs.inotify.max_user_watches=524288`).

## Commandes d'exploitation

```sh
sudo dfr-ctl status
sudo dfr-ctl peers
sudo dfr-ctl logs --limit 100
sudo dfr-ctl conflicts
sudo dfr-ctl restore ID_CONFLIT
sudo dfr-ctl pause
sudo dfr-ctl resume
sudo dfr-ctl resync
sudo dfr-ctl reload
```

Le tableau de bord est accessible sur `http://127.0.0.1:8080/`. Il affiche l'état local et vérifie la joignabilité SSH de chaque pair. Le navigateur de fichiers permet de parcourir les sous-répertoires de la racine partagée, créer/importer/modifier/télécharger/déplacer/renommer/supprimer des éléments ; ces changements locaux sont répliqués par le démon. L'interface permet aussi d'ajouter ou retirer des pairs déjà préparés pour l'accès SSH DFR. Les journaux sont filtrables et exportables en CSV/JSON, et les conflits peuvent être restaurés depuis l'interface. Pour un accès distant, placez le tableau derrière un proxy HTTPS authentifié.

La racine affichée par l'interface est celle définie dans `[node] root`; la navigation et les opérations restent confinées à cette racine. La racine par défaut `/srv/dfr/data` est autorisée par les unités systemd. Si vous configurez une autre racine, ajoutez-la aux directives `ReadWritePaths` des unités `dfr.service` et `dfr-web.service`, puis redémarrez les services.

## Développement et validation

Les tests unitaires et scénarios Debian sont dans `tests/`. Les tests unitaires tournent sur chaque push ; les scénarios maillés se lancent manuellement sur Linux :

```sh
scripts/build-deb.sh
bash tests/integration/run-docker.sh
```

Voir [la matrice de qualification](docs/ci-validation.md), [les scénarios d'intégration](tests/integration/README.md) et [la feuille de route](docs/roadmap.md).

La pipeline GitHub Actions s'exécute sur chaque push, pull request et déclenchement manuel. Elle compile le Python, exécute les tests unitaires et les linters, construit et installe le `.deb` sur Debian 12, puis publie un artefact téléchargeable pendant 30 jours. Un tag de version publie le paquet dans GitHub Releases après le succès du build. La CI exécute notamment le transport TLS réel sur trois nœuds en processus ; le maillage Docker reste à reprendre (C7). Voir la [matrice](docs/ci-validation.md) pour les scénarios qui restent à qualifier.

## Publier une release

Pour générer une release GitHub avec son paquet Debian, pousse un tag de version au format `vMAJOR.MINOR.PATCH` après avoir fusionné les changements à publier :

```bash
git tag -a v0.1.1 -m "DFR 0.1.1"
git push origin v0.1.1
```

La CI rejoue les tests et le build Debian sur ce tag. Si tout réussit, elle crée la GitHub Release avec des notes générées et y ajoute `dfr_<version>_all.deb`. Les pushes de branches et les pull requests continuent de publier un artefact de CI pendant 30 jours, sans créer de release.

## Spécification

- [Dossier de référence](docs/DFR%20%E2%80%93%20Dossier%20de%20r%C3%A9f%C3%A9rence%20pour%20l'%C3%A9quipe%20de%20d%C3%A9veloppement.pdf)
- [Décisions d'architecture](docs/architecture-decisions.md)
- [Configuration commentée](config/dfr.conf.example)

Licence à définir avant publication.
