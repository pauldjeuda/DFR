# Qualification (chantier C7) — 2026-12-16

Rapport honnête : ce qui a été **exécuté**, avec quel résultat, et ce qui **ne l'a pas été**. « Vert » ne veut pas dire
« qualifié pour la production ».

## Environnement réellement utilisé

Un conteneur **Ubuntu 24.04** (root, 4 cœurs, Python 3.13), **sans démon Docker et sans systemd**. La suite
`tests/qualification/` lance donc de **vrais processus** `python -m dfr.service` (3 nœuds, TLS 1.3 mutuel, appairage par
code à 6 chiffres, boucle locale), avec de vrais `tmpfs` et un vrai réglage `max_queued_events`. Le banc est dans
`tests/qualification/mesh.py` ; lancement : `DFR_QUALIF=1 python3 -m pytest tests/qualification -v` (ignoré sinon).

**Matrice Debian 12 / Debian 13 / Ubuntu 22.04 / Ubuntu 24.04 : NON EXÉCUTÉE.** Les fichiers `tests/integration/Dockerfile`,
`run-matrix.sh` et le job manuel `qualification` du CI sont écrits mais **jamais lancés**. Seule Ubuntu 24.04 (ce
conteneur) a servi. Les tests unitaires, eux, tournent déjà sur les 4 distributions dans le job CI `distributions` (C5).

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
| 9 | Redémarrage systemd après crash | — | `Restart=always` (exigence F10) | **NON EXÉCUTÉ** : pas de systemd. Seule la configuration de l'unité est testée. |
| 10 | Mise à jour du paquet conserve l'état | — | état et clés conservés | **NON EXÉCUTÉ** : pas de conteneur ni de `dpkg` sur système réel. |
| 11 | Racine démontée / vide : aucune suppression propagée | `test_11` | 0 suppression chez les pairs | **Réussi** |
| 12 | Pair absent 8 puis 40 jours | `test_c1_guards.py::test_peer_offline_40_days_*` et test à 8 jours (horloge injectée) | pas de résurrection, revue explicite | **Réussi (unitaire)** |
| 13 | Parcours d'un utilisateur non technique (Playwright, 2 conteneurs) | — | — | **NON EXÉCUTÉ** : 2 conteneurs avec `.deb` installé impossibles ici. Les écrans sont couverts en C6 (e2e Playwright contre un démon de démonstration). |
| 14 | Accès au dossier partagé : groupe `dfr` / hors groupe | — | — | **NON EXÉCUTÉ** : nécessite le `.deb` installé (création du groupe et des droits par `postinst`). |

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
