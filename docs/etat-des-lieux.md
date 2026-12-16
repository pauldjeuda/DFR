# État des lieux — DFR v0.1.0 (point de départ du chantier C0)

Document rédigé après lecture intégrale de `README.md`, `docs/*.md`, du dossier de référence (PDF), de `dfr/*.py`,
`scripts/*`, `packaging/debian/*`, `tests/**`, `.github/workflows/ci.yml` et du paquet de design (`design/`).

## 1. Base de référence mesurée

| Contrôle | Résultat au départ (commit `16e71c7`) |
|---|---|
| `pytest -q` | 42 tests passent (Python 3.13) |
| `ruff check dfr tests` | propre |
| Couverture (`pytest --cov --cov-branch`, mesurée en C0) | **52 % global** ; `daemon.py` 32 %, `watcher.py` 20 %, `cli.py` 55 %, `transport.py` 58 %, `web.py` 74 %, `state.py` 97 % |
| Python supporté déclaré | ≥ 3.11 (Ubuntu 22.04 fournit 3.10 : incompatible) |
| Exécutables ici | Python 3.10/3.11/3.12/3.13, Node 22, Chromium (Playwright). **Pas de démon Docker** dans cet environnement : les tests en conteneurs (C3, C4, C5, C7) ne peuvent pas être exécutés ici. |

## 2. Architecture réelle

- `dfr/daemon.py` (≈ 640 lignes) : boucle unique (inotify via `watcher.py`, debounce, réconciliation périodique), serveur de
  contrôle sur socket Unix (JSON par ligne), moteur de réplication, conflits, tombstones, corbeille, versions.
- `dfr/transport.py` : **rsync sur SSH** (ControlMaster) ; opérations distantes = `dfr-ctl --remote-json <op>` exécuté sur
  le pair via SSH, filtré par `scripts/ssh-gate`.
- `dfr/cli.py` : `dfr-ctl` (commandes locales) **et** implémentation des opérations distantes (`list`, `stat`, `hash`,
  `apply-delete`, `apply-rename`, `save-conflict`, `restore-conflict`, `begin-apply`, `record`).
- `dfr/state.py` : SQLite (WAL) — `files`, `tombstones`, `operations`, `peers`, `conflicts`, `meta`.
- `dfr/web.py` + `webserver.py` : Flask/gunicorn sur loopback, une page HTML + `static/app.js`, navigateur de fichiers CRUD,
  gestion des pairs, journaux et export CSV/JSON. Aucune authentification (choix produit conservé, cf. C6).
- Paquet : `packaging/debian/*`, dépend de `rsync`, `openssh-client`, `openssh-server`, services **désactivés** après
  installation, configuration manuelle de `/etc/dfr/dfr.conf` et échange manuel de clés SSH.

## 3. Écarts entre le dossier de référence et le code

| # | Dossier de référence | Code actuel | Gravité | Chantier |
|---|---|---|---|---|
| E1 | §4.5 LWW sur mtime « avec chrony » ; perdant conservé | LWW sur mtime ; écart d'horloge > 2 s = avertissement seulement. Une horloge fausse peut faire perdre la « bonne » version (conservée, mais le gagnant est faux). | Haute | C2 |
| E2 | §4.6 les tombstones empêchent la résurrection | Purge après 7 jours **sans accord des pairs** : un pair absent plus longtemps ressuscite les fichiers supprimés. | Haute | C1 |
| E3 | §4.8 SHA-256 ; au-delà de 100 Mo, taille+mtime | Au-delà de `max_hash_size_mb` l'empreinte devient `meta:taille:mtime` : **aucune vérification d'intégrité** des gros fichiers. | Haute | C1 |
| E4 | §4.9 « rattrapage » : un nœud vide ne doit pas écraser le réseau | L'opération distante `list` **écrit** dans l'état du pair (crée des tombstones « maintenant » pour tout fichier connu mais absent du disque, supprime des lignes). Une racine démontée/vidée propage des suppressions de masse. | **Critique** | C1 |
| E5 | §6 sécurité | `ssh-gate` ne contrôle que le dernier argument rsync ; options intermédiaires non filtrées. | Moyenne | C3 (suppression de SSH) |
| E6 | §4.6 renommage de répertoires, arborescence identique partout | Les répertoires vides ne sont pas répliqués (`_sync_path` ignore les répertoires). | Moyenne | C1 |
| E7 | §3.3 `state` : index partagé | Une seule connexion SQLite partagée par la boucle et les threads du contrôle, sans verrou. | Haute | **C0 (fait)** |
| E8 | §4.10 journaliser les accès web | Chaque `GET` écrit une ligne `web_access` : la table `operations` gonfle. | Faible | C6 |
| E9 | §5.2 écoute 127.0.0.1 | Contrôle CSRF = comparaison `Origin`/`Host` : insuffisant contre le *DNS rebinding*. | Moyenne | C6 |
| E10 | §3.5 « C » pour le démon | Python (acté dans `architecture-decisions.md`, §3.6 du dossier le permet). | Info | — |
| E11 | §4.3 / F3 delta via rsync | Respecté tant que rsync reste le transport ; **sera perdu** avec TLS (C3) sauf delta de blocs. | À gérer | C3 |
| E12 | §5.2 routes `/api/nodes`, `/api/control/*` | Routes différentes de celles du design (`/api/devices`, `/api/sync/pause`). | Faible | C6 |
| E13 | F13 alertes | Aucun mécanisme d'alerte (seulement des lignes de journal). | Moyenne | C5/C6 |
| E14 | F12 installation par `.deb` | Le `.deb` ne démarre rien et exige une configuration manuelle + clés SSH. | Haute (produit) | C5 |
| E15 | Schéma d'état | Aucune version de schéma : toute évolution aurait cassé les bases existantes. | Haute | **C0 (fait)** |
| E16 | §2.2 `requires-python` | `>=3.11`, incompatible avec Ubuntu 22.04. | Haute | **C0 (fait)** |

## 4. Livré par C0

1. `requires-python >=3.10`, `Flask>=2.0` ; suite verte sur Python 3.10 (avec Flask 2.0.1 / Werkzeug 2.0.2, comme
   Ubuntu 22.04), 3.11, 3.12 et 3.13.
2. `PRAGMA user_version` et migrations versionnées de `state.db` (`dfr/state.py`, `MIGRATIONS`). Une base v0.1.0 (sans
   `user_version`) est adoptée sans perte ; une base plus récente que le logiciel est refusée sans être modifiée ; une
   migration qui échoue est annulée entièrement.
3. Accès SQLite sérialisé : `LockedConnection` (RLock, résultats matérialisés avant libération du verrou,
   `transaction()` atomique), `record_file` et `add_tombstone` deviennent atomiques.
4. CI : matrice Python 3.10/3.11/3.12 avec couverture, et matrice de conteneurs `debian:12`, `debian:13`,
   `ubuntu:22.04`, `ubuntu:24.04` avec les paquets Python **de la distribution**.
5. `design/` copié depuis `DFR-design-v1.zip` (sans `_source-conception/`, à ignorer selon `design/README.md`).
6. Aucun changement de comportement fonctionnel (les 42 tests d'origine passent inchangés).

## 5. Non vérifié à ce stade

- La matrice de conteneurs de distributions n'a **pas** pu être exécutée localement (pas de Docker) ; elle est définie
  dans la CI et sera vérifiée par GitHub Actions. En remplacement, Python 3.10 + Flask 2.0.1 a été exécuté ici.
- La compatibilité avec les versions exactes de Debian 12 (Flask 2.2.2), Debian 13 et Ubuntu 24.04 n'est vérifiée
  que par la suite exécutée avec Flask 3.1 ici ; la CI de conteneurs le confirmera.
