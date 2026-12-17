# Traçabilité des exigences du dossier de référence

Colonne « Test » : mise à jour à chaque chantier. `—` = aucun test automatisé à ce jour. Les mesures chiffrées sont
consignées dans `docs/performance.md` (chantiers C3 et C7).

## Exigences fonctionnelles

| ID | Exigence | Prio | Chantier | Test qui le prouve | État |
|---|---|---|---|---|---|
| F1 | Détecter création, modification, suppression, renommage (inotify) | M | C0/C7 | `tests/unit/test_sync_engine.py` (partiel) ; scénario 1 de C7 | Partiel |
| F2 | Répliquer vers tous les pairs | M | C3/C7 | `tests/unit/test_net_cluster.py` (3 nœuds réels, TLS) ; `replication.bats` à refaire en C7 | Couvert (3 nœuds en processus) |
| F3 | Transfert différentiel | M | C3 | `test_large_file_push_sends_only_changed_blocks`, `test_large_file_fetch_pulls_only_changed_blocks` ; mesure 1 Gio dans `docs/performance.md` | Couvert (limite : blocs fixes) |
| F4 | Multi-maître bidirectionnel | M | C2/C7 | `replication.bats` (manuel) | Manuel |
| F5 | Push temps réel + pull de réconciliation | M | C3/C7 | `tests/unit/test_sync_engine.py` | Partiel |
| F6 | LWW avec conservation du perdant | M | C2 | — (propriétés en C2) | À faire |
| F7 | Journalisation de toutes les opérations | M | C6 | `tests/unit/test_web.py` (filtres/export) ; écran Activité (`tests/e2e`) ; C1 journalise `safety_pending`, `root_unavailable`, `review_needed` | Partiel (colonne « Par » approximative) |
| F8 | Authentification par clés, utilisateur dédié | M | C3/C4 | remplacé par TLS 1.3 mutuel : `tests/unit/test_net.py` (pair inconnu, certificat expiré, identité changée, chemins) ; shell `dfr` = `nologin` | Couvert (unitaire) ; appairage par code en C4 |
| F9 | Intégrité après réplication | M | C1 | `test_300_mib_file_is_fully_hashed_without_meta_fallback`, `test_hash_is_streamed_not_loaded_in_memory`, `test_corrupted_transfer_is_rejected_before_it_reaches_the_root` | Couvert (unitaire) |
| F10 | Redémarrage automatique systemd | M | C5/C7 | `Restart=always` (`test_units_are_hardened_and_restart_automatically`) ; coupure réelle (`kill -9`) en C7 | Configuré, non éprouvé |
| F11 | Interface web : état, logs, pause/reprise, resync | M | C6 | `tests/unit/test_web.py`, `tests/unit/test_c6_web.py`, `tests/e2e/` (14 écrans, axe) | Couvert (14 écrans ; écarts : `docs/ui-ecarts-design.md`) |
| F12 | Installation par `.deb` | S | C5 | installation, réinstallation et purge réellement exécutées sur Ubuntu 24.04 (sandbox) ; CI `package` mise à jour | Couvert (1 distribution) |
| F13 | Alertes en cas d'échec | S | C5/C6 | `dfr-notify` : `tests/unit/test_c5_packaging.py` (notifications) ; écran d'alertes en C6 | Partiel |
| F14 | Export CSV/JSON, filtres | S | C6 | `tests/unit/test_web.py`, `tests/unit/test_c6_web.py` | Couvert |
| F15 | Configuration depuis l'interface | C | C6 | `tests/unit/test_c6_web.py` (paramètres, profil, validation négative) | Couvert |

## Seuils chiffrés (§2.2 et §10)

| Domaine | Seuil du dossier | Chantier | Test / mesure | Résultat mesuré |
|---|---|---|---|---|
| Latence de détection | < 2 s | C7 | scénario 1 (`test_01d`) | **tenu** : médiane 0,25 s, max 0,28 s (2026-12-16) |
| Réplication fichier < 1 Mo (LAN) | < 5 s de bout en bout | C7 | scénario 1 / IT-01 | **tenu** : max 0,28 s (boucle locale) |
| CPU du démon au repos | < 2 % (cible à confirmer) | C7 | `test_01c` | **tenu** à 10 000 fichiers après le chantier perf (PR #11) : 0,4–0,5 % (3 mesures concordantes sur 3 nœuds ; avant : 14 %) ; seuil inchangé |
| Mémoire à 10 000 fichiers | < 50 Mo (cible à confirmer) | C7 | `test_01c` | **tenu, marge faible** : mémoire **privée** (mesure précisée par le propriétaire) 33–48 Mio (autre essai : 53 Mio sur un nœud = non tenu) ; RSS 57–72 Mio ; seuil inchangé |
| Rattrapage après indisponibilité | au plus tard à la réconciliation suivante | C7 | IT-13 | non mesuré |
| Pas de SPoF | maillage fonctionne avec un nœud en moins | C7 | IT-13 | manuel |
| Installation | < 15 min par nœud, Debian vierge | C5/C7 | scénario 13 | non mesuré |
| Couverture tests unitaires du cœur | ≥ 70 % (cible dossier) ; ≥ 85 % (objectif de ce projet) | tous | `pytest --cov` | **87 %** (2026-12-17, 503 tests unitaires, `pytest tests/unit --cov=dfr`) ; 52 % au départ (C0) ; 81 % avant ce chantier |
| IT-07 : 1 Go modifié sur 1 Mio | < 20 Mio transférés | C3 | `tests/perf/bench_transport.py` | **≈ 1,0 Mio** (voir `docs/performance.md`) |
| IT-12 : 30 min sans écho | compteur stable | C7 | — | non mesuré |
| IT-15 : horloge +5 min | alerte émise (`clock_drift`) ; la décision de version n'en dépend plus | C2/C7 | `test_sequential_edit_*clock_one_hour*` | décision indépendante de l'horloge ; alerte à tester en C7 |
| IT-17 : accès non autorisé refusé | refus journalisé | C3 | `test_refusals_are_logged_without_telling_the_client`, `test_unpaired_client_*` | Couvert (unitaire) |

## Garde-fous C1 (exigences du prompt, hors dossier de référence)

| Garde-fou | Test |
|---|---|
| `list` en lecture seule | `test_remote_list_never_writes_state` |
| Sentinelle / racine démontée ou vidée | `test_unmounted_root_blocks_everything_and_propagates_nothing`, `test_root_emptied_by_mistake…`, `tests/unit/test_daemon_process.py` |
| Suppression massive (500 fichiers) | `test_mass_delete_of_500_files_is_held_then_confirmed`, `…cancel_restores…`, `…percentage…`, `…remote_mass_delete…` |
| Tombstones par acquittement, pair 8 j / 40 j | `test_tombstone_survives_retention…`, `test_peer_offline_40_days…` |
| SHA-256 des gros fichiers | `test_300_mib_file…` |
| Répertoires vides | `test_empty_directories_are_created_and_deleted_on_peers` |

## Découverte et appairage (C4, exigences du prompt)

| Exigence | Test |
|---|---|
| Code à 6 chiffres, 5 min, 5 essais, usage unique | `test_wrong_code_is_refused_and_locks_after_five_attempts`, `test_code_expires_after_five_minutes`, `test_pairing_exchanges_certificates_and_forbids_reuse` |
| Code non exposé à une attaque hors ligne / intermédiaire | `tests/unit/test_c4_pairing.py` (SPAKE2, `test_man_in_the_middle_without_the_code_is_detected`) |
| Découverte UDP sans fuite de données | `test_discovery_*` |
| Pare-feu : détecter, ne jamais modifier | `test_firewall_*` |
| Révocation | `test_two_real_daemons_pair_replicate_then_revoke`, `test_revoked_peer_is_cut_off_on_a_live_connection` |
