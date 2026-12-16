# Décisions d'architecture

La version 1 du dossier de référence autorise un démon Python si l'équipe acte ce choix en phase 0. DFR retient Python 3.10 (minimum) pour le démon afin d'implémenter et maintenir les règles de réplication, conflits, tombstones et contrôle local dans un code commun. Le noyau Linux, SQLite et systemd restent les mécanismes du système.

| Sujet | Décision |
|---|---|
| Démon | Python 3.10+, surveillance inotify via libc, sans dépendance Python pour inotify |
| Configuration | INI (`/etc/dfr/dfr.conf`) |
| Transfert | TLS 1.3 mutuel, protocole propre de DFR (`docs/protocole-reseau.md`) ; ni SSH ni rsync depuis C3 |
| Index | SQLite en mode WAL |
| Contrôle local | Socket Unix, JSON par ligne |
| Conflit | mtime le plus récent ; égalité départagée par ordre lexicographique des identifiants ; version perdante archivée |
| Suppression | Tombstone synchronisé et mise en corbeille, rétention par défaut de 7 jours |
| Interface | Flask local sur loopback ; exposition réseau uniquement derrière HTTPS et authentification |

La sélection Python remplace le premier squelette C99, qui n'avait pas encore de moteur fonctionnel. Elle suit l'alternative explicitement admise au §3.6 du dossier de référence.

## Décisions du chantier C2 (cohérence indépendante des horloges)

| Sujet | Décision |
|---|---|
| Ordre des versions | **Vecteurs de versions** `{node_id: compteur}` par fichier et par tombstone (colonnes `files.vv`, `tombstones.vv`, schéma v3). Un nœud n'incrémente que son propre compteur, lors d'une modification locale constatée (empreinte différente de celle enregistrée). Aucune horloge n'intervient dans la décision « qui est plus récent ». |
| Conflit | Vecteurs concurrents (ni l'un ni l'autre ne domine, ou vecteurs égaux avec contenus différents) → conflit. Gagnant déterministe : mtime le plus récent, puis plus petit identifiant. **La version perdante est toujours conservée** (`.dfr/conflicts`). Le résultat reçoit `bump(merge(L, R))` : il domine les deux, donc aucun faux conflit ensuite. |
| Suppression | Le tombstone porte `bump(vecteur du fichier)`. Il l'emporte si son vecteur couvre celui du fichier ; sinon (modification concurrente ou postérieure) **la modification est conservée**. |
| mtime | Départage uniquement des versions *réellement concurrentes* et repli pour un pair sans vecteur (ancienne version). L'écart d'horloge reste signalé (informatif). |
| `stat.dirty` | Un pair dont le disque diffère de son index (modification locale pas encore enregistrée) répond `dirty` : l'appelant ne décide rien. Évite d'écraser une modification non encore vue (voir limite ci-dessous). |
| Migration | Les états existants reçoivent `{"_init":1}` partout : contenus identiques = versions égales, contenus différents = concurrents. |
| Horloge injectable | `dfr/clock.py` (`now()`, `now_ns()`, `set_source()`), utilisée par l'état, les garde-fous et la purge. |

**Limite connue de C2, fermée par C3** : l'ancien transport rsync pouvait écraser un fichier que l'utilisateur venait de
modifier avant que son démon ne l'ait vu. Le dépôt TLS est désormais conditionnel (voir ci-dessous).

## Décisions du chantier C3 (transport TLS 1.3 mutuel)

| Sujet | Décision |
|---|---|
| Remplacement de SSH/rsync | Protocole maison sur TLS 1.3 dans `dfr/net/` (serveur dans le démon, client dans `dfr/transport.py`). Dépendance : `python3-cryptography` (génération des certificats ; le TLS lui-même vient du module `ssl` de Python). Supprimés : `ssh-gate`, `setup-ssh.sh`, `dfr-shell`, ControlMaster, paquets `rsync`/`openssh-*`. Le compte `dfr` a pour shell `nologin`. |
| Identité | Certificat auto-signé ECDSA P-256 par nœud ; identité = SHA-256 du certificat ; confiance = certificat présent dans `peers_dir` **et** pair déclaré dans `[peers]`. Pas d'AC. |
| Reuse du code d'index | Les opérations d'index passent par `dfr.cli.remote` (liste blanche) : le comportement de C1/C2 (garde-fous, vecteurs) est inchangé. |
| Écriture conditionnelle | Un dépôt est refusé (`busy`) si le fichier local diffère de l'index (édition non encore vue). Rejoué ensuite par le mécanisme de reprise du démon. |
| Intégrité | SHA-256 vérifié à l'arrivée dans les deux sens, partiel dans `.dfr/tmp`, `rename` atomique, 3 retransmissions avant échec. |
| Delta (F3) | Blocs fixes de 1 Mio pour les fichiers ≥ 16 Mio ; base vérifiée (`base_sha256`) avant application, sinon repli sur un envoi complet. Limite : une insertion au milieu retransfère la suite du fichier. |
| Parallélisme | `[sync] max_parallel_transfers` (4 par défaut) ; petits fichiers (≤ 256 Kio) regroupés par lots de 200 / 4 Mio, un seul fsync d'index par lot. |
| Anciens champs | `[ssh]` est ignoré s'il reste dans un fichier existant (aucune erreur) ; pairs au format `utilisateur@hôte` encore acceptés (l'utilisateur est ignoré), port optionnel `hôte:port`. |
| Incompatibilité | Pas de passerelle avec la v0.1.0 : mise à niveau de **tous** les nœuds ensemble (`docs/protocole-reseau.md`). |

## Décisions du chantier C5 (installation sans configuration)

| Sujet | Décision |
|---|---|
| Installation | `apt install ./dfr.deb` suffit : aucune question, aucun mot de passe. Services activés **et démarrés** à l'installation (`dh_installsystemd` par défaut). |
| Configuration | `/usr/share/dfr/dfr.conf.default` copiée vers `/etc/dfr/dfr.conf` **seulement si absente** ; l'identifiant du nœud vient du nom d'hôte. Fichier hors `conffiles` : une mise à niveau n'écrase jamais une configuration modifiée. |
| Droits | Compte `dfr` en `nologin`, groupe `dfr`, `/srv/dfr/data` en `2775` (setgid) et `UMask=0002` du démon : tout fichier créé reste modifiable par le groupe. Les comptes humains (uid 1000–59999, shell de connexion) sont ajoutés au groupe `dfr` à l'installation. Un compte créé *après* l'installation doit être ajouté par l'administrateur (limite documentée, message clair dans `dfr-open`). |
| Durcissement systemd | `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp/Devices`, protections noyau, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, `CapabilityBoundingSet=` vide, `SystemCallFilter=@system-service`, `NoNewPrivileges`, `Restart=always`. Non retenu : `MemoryDenyWriteExecute` (risque avec `ctypes`/inotify, non éprouvé). |
| Lanceur | `dfr-open` (menu « DFR ») crée `~/DFR` → `/srv/dfr/data` sans jamais écraser un élément existant, signale en français ce qui manque, ouvre l'interface (ou le dossier avec `--dossier`). |
| Notifications | `dfr-notify` (démarrage de session, `/etc/xdg/autostart`) interroge le socket local et n'avertit que des nouveautés (suppression massive en attente, dossier introuvable, pair absent, conflit, arrêt) ; `notify-send` si présent, sinon sortie texte. |
| Désinstallation | `purge` supprime l'état interne, la configuration et le compte ; **jamais `/srv/dfr/data`**. |

## Décisions du chantier C6 (interface web)

| Sujet | Décision |
|---|---|
| Gabarits | Jinja + JavaScript natif (`dfr/static/app.js`), une feuille de style à jetons (`dfr/static/dfr.css`), polices locales (`static/fonts`). Tout contenu dynamique passe par `textContent` : aucun `innerHTML` (vérifié par un test). Aucune ressource externe. |
| Pas de mot de passe | Un seul profil par machine (`state_dir/profile.json`) : nom, couleur, préférences. Premier lancement : redirection vers l'assistant (`/bienvenue`). Le profil n'est **pas** une identité de sécurité. |
| Protections | Contrôle de l'en-tête `Host` (boucle locale ; adresses IP/nom d'hôte seulement si « accès depuis un autre ordinateur » est activé, **désactivé par défaut**), `Origin` et `Sec-Fetch-Site`, jeton CSRF (`X-CSRF-Token` = HMAC d'un secret `state_dir/web-secret` en `0600`, commun aux processus gunicorn), en-têtes CSP/`X-Frame-Options`/`nosniff`/`no-store`. |
| Temps réel | SSE `/api/events` borné (3 flux simultanés, 55 s, reconnexion automatique), repli par interrogation toutes les 5 s. |
| Pause par appareil | Marqueur `<id>.paused` dans le dossier de confiance : le transport refuse l'appareil, le serveur coupe ses sessions ouvertes. |
| Dossier partagé | Modifiable depuis l'interface **seulement tant qu'aucun fichier n'est suivi** (sinon refus explicite) ; chemins système refusés. |
| Résolution de conflit | `a` garde la version actuelle, `b` restaure la version archivée, `both` crée une copie nommée « (copie de X) » ; le conflit passe à `resolved` et l'opération est journalisée. |
| Appairage | Code affiché d'un côté, saisi de l'autre (voir `docs/ui-ecarts-design.md`). |
