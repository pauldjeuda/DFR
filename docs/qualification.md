# Qualification (chantier C7) — 2026-12-16

Rapport honnête : ce qui a été **exécuté**, avec quel résultat, et ce qui **ne l'a pas été**. « Vert » ne veut pas dire
« qualifié pour la production ».

## Environnement réellement utilisé

Un conteneur **Ubuntu 24.04** (root, 4 cœurs, Python 3.13), **sans démon Docker et sans systemd**. La suite
`tests/qualification/` lance donc de **vrais processus** `python -m dfr.service` (3 nœuds, TLS 1.3 mutuel, appairage par
code à 6 chiffres, boucle locale), avec de vrais `tmpfs` et un vrai réglage `max_queued_events`. Le banc est dans
`tests/qualification/mesh.py` ; lancement : `DFR_QUALIF=1 python3 -m pytest tests/qualification -v` (ignoré sinon).

**Matrice (mise à jour du 2026-12-17).** Un démon Docker a finalement pu être lancé à la main dans cet environnement
(`dockerd`, images tirées par le proxy). **Ubuntu 22.04 et Ubuntu 24.04 : EXÉCUTÉES avec le `.deb` installé** — suite
`tests/qualification/` complète : 17 réussis sur chacune (≈ 11 min), y compris `test_01c` (10 000 fichiers, seuils mémoire et
CPU). **Debian 12 et Debian 13 : NON VÉRIFIÉES** — le proxy de l'environnement ne laisse pas passer `deb.debian.org`
(`Could not resolve`), l'image ne peut pas installer ses dépendances ; à lancer sur un hôte sans cette restriction.
Les tests unitaires tournent déjà sur les 4 distributions dans le job CI `distributions` (C5). Le job manuel
`qualification` du CI n'a, lui, jamais été lancé.

## Les 14 scénarios

| # | Scénario | Test | Critère numérique | Résultat |
|---|---|---|---|---|
| 1 | Création / modification / suppression / renommage sur 3 nœuds | `test_01a` | état identique sur 3 nœuds (SHA-256) | **Réussi** (*) |
| 1 | Rafale de 1 000 fichiers | `test_01b` | < 60 s, 2 pairs identiques | **Réussi** : 6,6 s |
| 1 | Arborescence de 10 000 fichiers | `test_01c` | < 900 s, files vides ; mémoire < 50 Mo ; CPU repos < 2 % | **Réussi après le chantier perf (PR #11)** : convergence 94 s ; mémoire privée 48 / 34 / 33 Mio ; CPU au repos 0,4 / 0,5 / 0,5 % (avant : 625 s, 72–78 Mio de RSS, 14 %). Variabilité : un autre essai a donné 53 Mio sur un nœud ; voir `docs/performance.md` |
| 1 | Latence petit fichier | `test_01d` | < 5 s | **Réussi** : médiane 0,25 s |
| 2 | Coupure réseau pendant un transfert, reprise | `test_02` | SHA-256 identique, 1 seul fichier, aucun partiel visible | **Réussi** (pair rendu muet par SIGSTOP, pas une vraie coupure réseau) |
| 3 | Disque plein (tmpfs 12 Mio) | `test_03` | aucun fichier tronqué visible ; reprise après libération | **Réussi** ; message clair ajouté (voir trouvailles) |
| 4 | `kill -9` pendant un lot, redémarrage | `test_04` | 500 fichiers, aucun doublon ni résidu, rattrapage dans les deux sens | **Réussi** |
| 5 | Débordement inotify (`max_queued_events=16`) | `test_05` | convergence sans action, `inotify_overflow` journalisé | **Réussi** |
| 6 | Dérive d'horloge | `test_c2_versions.py::test_*clock_one_hour*`, `test_truly_concurrent_edits_*` | convergence, aucune perte | **Réussi (unitaire, horloge injectée)** ; pas de test sur processus réels (libfaketime absent) |
| 7 | Fichier corrompu en transit | `test_net.py::test_corruption_on_{download,upload}_*`, `test_c1_guards.py::test_corrupted_transfer_*` | détecté, retransmis, rien dans la racine | **Réussi (unitaire sur TLS réel)** |
| 8 | Conflits concurrents | `test_net_cluster.py::test_concurrent_edits_keep_both_versions_*`, `test_c2_versions.py` | perdant conservé et restaurable | **Réussi (unitaire)** |
| 9 | Redémarrage systemd après crash | — | `Restart=always` (exigence F10) | **Réussi (Ubuntu 24.04, conteneur avec systemd)** : `tests/integration/systemd_checks.sh`, 11 contrôles — relance en 4 s après chacun de 3 `kill -9`, `dfr-ctl` répond ensuite, unités activées au démarrage. A révélé 2 défauts du paquet, corrigés (voir ci-dessous). Non vérifié : redémarrage de la machine entière. |
| 10 | Mise à jour du paquet conserve l'état | — | état et clés conservés | **Réussi (Ubuntu 22.04 et 24.04)** : `tests/integration/package_checks.sh`, 19 contrôles chacune — mise à jour vers une version supérieure : configuration locale, identifiant du nœud, état TLS et fichiers de l'utilisateur conservés ; retrait puis purge ne suppriment jamais `/srv/dfr/data`. Limite : la « version précédente » est le même paquet re-versionné (99.0.0), pas une vraie 0.1.0 (autre format d'état). |
| 11 | Racine démontée / vide : aucune suppression propagée | `test_11` | 0 suppression chez les pairs | **Réussi** |
| 12 | Pair absent 8 puis 40 jours | `test_c1_guards.py::test_peer_offline_40_days_*` et test à 8 jours (horloge injectée) | pas de résurrection, revue explicite | **Réussi (unitaire)** |
| 13 | Parcours d'un utilisateur non technique (Playwright, 2 conteneurs) | — | — | **Réussi, un essai (2026-12-17)** : `tests/integration/journey_two_machines.sh` — 2 conteneurs Ubuntu 24.04 avec systemd et le `.deb` installé, navigateur réel (Playwright) dans l'espace réseau de chaque conteneur : assistant de bienvenue, code à 6 chiffres affiché sur A et saisi sur B (« Appareil ajouté »), fichier déposé sur A reçu sur B en 2 s et visible dans l'interface de B, fichier de B reçu sur A en 1 s, suppression propagée en 1 s. Limites : fichiers créés par `docker exec` (pas par un gestionnaire de fichiers), adresse de A saisie à la main (la découverte automatique n'est pas testée entre conteneurs), double-clic d'installation, icône du menu et notifications de bureau non testés ; navigateur sur l'hôte, pas dans les conteneurs. |
| 14 | Accès au dossier partagé : groupe `dfr` / hors groupe | — | — | **Réussi (Ubuntu 22.04 et 24.04)** : `package_checks.sh` — dossier `2775 dfr:dfr`, membre du groupe : écrit (fichier créé en groupe `dfr`, setgid) ; hors groupe : lit mais n'écrit pas et ne lit pas l'état interne `/var/lib/dfr`. |

(*) `test_01a` n'a plus de pause artificielle depuis la correction de la suppression perdue (voir ci-dessous) ; `test_01e` (8 essais sur maillages neufs) couvre le cas exact.

## Trouvailles

**Défauts réels corrigés dans cette branche** (avec test de non-régression, vérifié rouge sans le correctif) :

1. **Appairage consécutif** : démarrer un nouveau code juste après un appairage échouait avec « Address already in use »
   (fermeture asynchrone du port). `PairingHost` réessaie désormais pendant 3 s (`dfr/net/pairing.py`).
2. **Inventaire > 1 Mio** : à partir d'environ 7 000–10 000 fichiers, la liste envoyée pour la réconciliation dépassait la
   limite de trame ; la réconciliation échouait pour toujours (« liaison interrompue », file bloquée). L'inventaire est
   désormais paginé (1 500 entrées par page, curseur), côté serveur (`dfr/cli.py`) et client (`dfr/transport.py`).
3. **Disque plein côté récepteur** : l'émetteur ne voyait qu'une connexion coupée. Le récepteur répond maintenant
   `disk_full` / « espace disque insuffisant sur ce poste » ; les fichiers partiels restent dans `.dfr/tmp` (invisibles).

4. **Suppression perdue (corrigé le 2026-12-16)** : un fichier supprimé par l'utilisateur aussitôt après son arrivée pouvait
   réapparaître partout. Banc : maillage de 3 démons tout juste appairé, `reste.txt` déjà répliqué (sinon la racine vide
   déclenche la protection C1, voulue), `f.txt` créé sur a, supprimé sur b dès qu'il apparaît. **Avant : 8 échecs sur 20.
   Après : 0 échec sur 30** (mêmes conditions), et 8 essais sur 8 dans `test_01e`. Trois causes, trois correctifs :
   * l'inventaire d'un pair annonçait des fichiers pas encore enregistrés par leur auteur (vecteur de versions vide) ; le
     destinataire les récupérait, puis sa propre suppression était jugée « concurrente » d'une modification et perdait.
     L'inventaire marque maintenant ces entrées `dirty` et la réconciliation les ignore pour cette passe ;
   * un envoi arrivant pendant que la suppression locale n'était pas encore enregistrée recréait le fichier : le récepteur
     le refuse (`busy`, l'émetteur réessaie) ;
   * un envoi décidé avant une suppression mais arrivant après elle l'emportait : le récepteur compare maintenant l'envoi
     au tombstone (vecteurs, sinon date) et refuse si la suppression le couvre.
   Un quatrième défaut, trouvé en route, est corrigé aussi : un fichier **recréé** après sa suppression repartait avec un
   compteur neuf et était re-supprimé par l'ancien tombstone ; il hérite maintenant du vecteur du tombstone.
   Tests de non-régression : trois dans `tests/unit/test_net_cluster.py`, `test_01e` en processus réels.

**Limites connues, NON corrigées :**

* **Limite de mesure** : 0 échec sur 30 n'est pas une preuve d'absence (borne haute à 95 % ≈ 10 %) ; seule une campagne plus longue,
  sur plusieurs machines, la réduirait. Un fichier **seul** dans le dossier partagé, supprimé, vide la racine : DFR le traite
  comme un disque perdu (C1) et le restaure depuis les pairs — comportement voulu, mais surprenant pour l'utilisateur.
* **Seuils mémoire et CPU à 10 000 fichiers** : tenus après la PR #11, avec une marge mémoire faible et variable (voir `docs/performance.md`).
* Pairs b↔c se retransmettent des fichiers déjà reçus de a (travail redondant).
* L'état « disque plein » n'est pas encore présenté à l'utilisateur dans l'interface (hors périmètre).
* Scénario 2 : un pair figé (SIGSTOP) n'est pas une coupure réseau (perte de paquets, RST, changement d'adresse).
* Un seul passage par mesure, aucune distribution autre qu'Ubuntu 24.04, aucun réseau réel.

## Comment relancer

```bash
DFR_QUALIF=1 python3 -m pytest tests/qualification -v -k "not 01c"   # ≈ 3 min
DFR_QUALIF=1 python3 -m pytest tests/qualification -v -s -k 01c      # ≈ 16 min
bash tests/integration/run-matrix.sh                                  # 4 distributions, hôte Docker (jamais exécuté)
```
