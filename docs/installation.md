# Installation

DFR s'installe avec **un seul fichier `.deb`**, sur Debian 12/13 et Ubuntu 22.04/24.04 (voir l'état de vérification en bas).

## Pour une personne qui n'utilise pas la ligne de commande

1. Double-cliquez sur le fichier `dfr_0.2.0_all.deb`.
2. Dans la fenêtre du gestionnaire de logiciels, cliquez sur **Installer**.
3. Ouvrez le menu des applications et cliquez sur **DFR**.

Aucun mot de passe de configuration, aucune commande, aucun fichier à modifier. Si vous aviez une session ouverte avant
l'installation, fermez-la puis rouvrez-la une fois : DFR vous l'indique.

Ce qui est fait pour vous : création du compte système `dfr` (sans connexion possible), de la configuration
(`/etc/dfr/dfr.conf`), du dossier partagé `/srv/dfr/data` (raccourci `~/DFR`), démarrage automatique et redémarrage en cas
d'arrêt, ajout de votre compte au groupe `dfr`.

## En ligne de commande (administrateur)

```bash
sudo apt install ./dfr_0.2.0_all.deb
```

Pour construire le paquet depuis les sources :

```bash
scripts/build-deb.sh
```

## Mise à jour depuis la v0.1.0

La v0.1.0 utilisait SSH et rsync ; la v0.2.0 utilise TLS. Les deux **ne se parlent plus**.

1. Faites une **sauvegarde indépendante** du dossier partagé et de `/var/lib/dfr/state.db`.
2. Installez la v0.2.0 sur **tous** les ordinateurs, dans la même journée (`sudo apt install ./dfr_0.2.0_all.deb`).
   Votre configuration est conservée ; la base `state.db` est migrée sans perte au premier démarrage.
3. Sur chaque ordinateur, rouvrez la session, ouvrez **DFR** et **appairez à nouveau** les appareils par code
   (`docs/appairage.md`). Les anciennes clés SSH ne servent plus.
4. Si le dossier partagé est vide alors que DFR connaît des fichiers, DFR **refuse** de répliquer (protection voulue) :
   vérifiez le disque, puis confirmez dans l'écran Sécurité.

Retour en arrière : réinstallez le paquet 0.1.0 et restaurez la sauvegarde de `state.db`.

## Désinstallation

`sudo apt remove dfr` conserve la configuration ; `sudo apt purge dfr` la supprime. Dans les deux cas, le dossier partagé
`/srv/dfr/data` **n'est jamais supprimé**.

## État de vérification (honnête)

Exécuté pour de vrai : construction, installation, réinstallation et purge sur **Ubuntu 24.04** (sans systemd actif).
**Non vérifié** : Debian 12/13, Ubuntu 22.04 (la CI les couvre pour les tests unitaires seulement), démarrage par systemd,
double-clic dans un vrai gestionnaire graphique, mise à jour depuis une vraie v0.1.0.
