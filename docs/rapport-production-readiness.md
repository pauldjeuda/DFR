# Rapport de préparation à la production — DFR (état d'avancement)

**Ce rapport est volontairement honnête : la mission complète (C0 à C8) n'est PAS terminée.** Trois chantiers sur neuf
sont livrés et prouvés (C0, C1, C2). Les six autres (C3 à C8) ne sont pas commencés. DFR n'est donc **pas** encore
« installable en un seul `.deb` par un non-initié » : le produit fini décrit dans la mission n'existe pas à ce jour.

## 1. Chantiers → PR → état → preuves

| Chantier | PR | État | Preuves |
|---|---|---|---|
| C0 Fondations | [#1](https://github.com/pauldjeuda/DFR/pull/1) | **Livré** (CI de conteneurs non vérifiée ici) | 42 → 49 tests ; suite verte Python 3.10 (Flask 2.0.1) / 3.11 / 3.12 / 3.13 ; migration v0.1.0 → schéma testée ; test de concurrence SQLite |
| C1 Garde-fous | [#2](https://github.com/pauldjeuda/DFR/pull/2) (base : #1) | **Livré** (unitaire + simulation en processus + démon réel ; conteneurs non vérifiés) | 80 tests ; `docs/securite-des-donnees.md` |
| C2 Vecteurs de versions | [#3](https://github.com/pauldjeuda/DFR/pull/3) (base : #2) | **Livré** (idem) | 298 tests, dont 200 graines de convergence 2–5 nœuds, horloges ±1 h |
| C3 Transport TLS mutuel | — | **Non commencé** | — |
| C4 Découverte et appairage | — | **Non commencé** | — |
| C5 Installation zéro configuration | — | **Non commencé** | — |
| C6 Interface web (14 écrans) et API | — | **Non commencé** | — |
| C7 Qualification pannes/charge/distributions | — | **Non commencé** (Docker indisponible dans l'environnement de travail) | — |
| C8 Conformité, documentation, release | — | **Non commencé** (licence non fournie) | — |

Les PR sont **empilées** : #2 repose sur #1, #3 sur #2. Aucune n'a été fusionnée, aucun tag n'a été créé.

## 2. Exigences F1–F15 et seuils

Voir `docs/exigences-trace.md` (maintenu au fil des chantiers). Résumé :

| Élément | Résultat |
|---|---|
| F6 (conflits, perdant conservé), F9 (intégrité SHA-256) | **Couverts par des tests unitaires/simulation** |
| F1, F2, F4, F5, F7, F11, F12, F14, F15 | Partiellement couverts (tests existants de v0.1.0 + simulation) |
| F3 (delta), F8 (clés SSH → TLS), F10 (systemd), F13 (alertes) | **Non traités** (C3, C5, C6/C7) |
| Latence < 2 s / < 5 s, CPU < 2 %, mémoire < 50 Mo à 10 000 fichiers | **Non mesurés** (C7). Aucun seuil n'a été modifié. |
| Couverture | 52 % au départ → **70 %** global (cible du projet : ≥ 85 % hors `webserver.py` : **non atteinte**) |

## 3. Écrans du design (01–14)

Le paquet `design/` est copié dans le dépôt (sans `_source-conception/`). **Aucun des 14 écrans n'est implémenté** ;
aucune régression visuelle ni mesure d'accessibilité n'a été faite. Les états exposés par C1 (`dfr-ctl status|safety`)
suivent le format prévu pour `GET /api/status` et `GET /api/safety` (C6), afin d'éviter de refaire l'interface.

## 4. Écarts connus, risques résiduels, éléments non vérifiés

**Écarts avec la mission**
* Le produit n'est pas encore installable sans configuration : le `.deb` actuel dépend toujours de `rsync`/SSH et demande
  une configuration manuelle (écarts E5, E13, E14 de l'état des lieux).
* Messages de commit de C0 en français alors que l'historique est en anglais ; les suivants sont en anglais.
* Non ajouté : `LICENSE` / `debian/copyright` (le champ licence de la mission était vide ; un gabarit `TODO-LICENCE`
  aurait dû être créé en C8, non fait).

**Risques résiduels connus**
* Écrasement possible d'une modification locale pas encore vue du démon par un push rsync (fenêtre ≈ debounce) : à
  fermer par le protocole TLS de C3 (« écrire si l'empreinte locale = index »). Documenté dans `docs/architecture-decisions.md`.
* Suppressions unitaires poussées par un pair (`apply-delete`) : les premières jusqu'au seuil passent avant la
  suspension ; les lots de réconciliation sont, eux, évalués en entier (`docs/securite-des-donnees.md`).
* `dfr-ctl confirm-deletes` / `cancel-deletes` / `confirm-root` n'ont pas encore de boutons : l'utilisateur non technique
  ne peut pas les utiliser avant C6. **Tant que C6 n'est pas livré, une suppression massive suspendue exige un
  administrateur en ligne de commande.**
* Aucun mot de passe/aucune authentification web (décision produit) : toute personne utilisant la session de la machine
  peut administrer DFR ; la protection `Host`/`Origin`/CSRF reste à implémenter (écart E9 toujours ouvert).

**Non vérifié (à ne pas présenter comme acquis)**
* Matrice de conteneurs `debian:12/13`, `ubuntu:22.04/24.04` : définie dans la CI (#1), **jamais exécutée** (pas de
  démon Docker ici). Python 3.10 + Flask 2.0.1 (version d'Ubuntu 22.04) a été exécuté localement à la place.
* Tout test multi-nœuds réel (3 conteneurs), coupure réseau, disque plein, `kill -9`, débordement inotify, installation,
  mise à niveau et purge du `.deb`, `systemd-analyze`, `lintian`, `shellcheck` sur les nouveaux fichiers.
* Mesures de performance (aucune).
* `ssh-gate` : seule l'ajout de `mkdir` à la liste blanche a été fait ; non testé de bout en bout.

## 5. Décisions que le propriétaire doit prendre

1. **Licence** (MIT / Apache-2.0 / GPL-3.0-or-later / autre) — bloque C8.
2. Valider l'empilement des PR (#1 → #2 → #3) ou demander des PR indépendantes sur `master`.
3. Politique de rétention : tombstones 7 jours **et** acquittement ; pair « périmé » après 30 jours (`[safety] peer_stale_days`).
4. Confirmer que `percent_min_files = 10` (ajouté pour ne pas bloquer « 1 fichier sur 3 ») convient.
5. Autoriser l'exécution de la CI sur ces branches (la matrice de conteneurs y sera exécutée pour la première fois).
6. Fournir un environnement avec Docker/systemd (ou valider la CI GitHub comme banc d'essai) pour C3–C7.

## 6. Mise à niveau depuis la v0.1.0 (ce qui est vrai à ce jour)

* `state.db` est migré automatiquement du schéma v0 (sans `user_version`) au schéma v3 au premier démarrage ; une base plus
  récente que le logiciel est refusée sans être modifiée. Sauvegardez `/var/lib/dfr/state.db` avant la mise à niveau.
* À la première exécution, le dossier partagé reçoit `.dfr/root-id`. Si le dossier est **vide** alors que la base connaît
  des fichiers, le démon refuse de démarrer la réplication (`root_unavailable`) : c'est voulu (`dfr-ctl confirm-root`).
* **Mettre à niveau tous les nœuds ensemble** : le protocole SSH a été étendu (vecteurs de versions, argument
  supplémentaire de `apply-delete`, opération `mkdir`). Un nœud v0.1.0 reste partiellement compatible (repli sur mtime)
  mais ce mélange n'est ni testé ni supporté.
* La mise à niveau par `apt install ./dfr_*.deb` n'a pas été exécutée dans cet environnement.

## 7. Prochaines étapes recommandées (ordre de travail)

1. **C3** (TLS mutuel, delta de blocs, écriture conditionnelle) — c'est lui qui ferme le risque d'écrasement et supprime SSH/rsync.
2. **C4** (découverte, appairage par code à 6 chiffres) puis **C5** (paquet sans configuration, groupe `dfr`, lanceur).
3. **C6** (API + 14 écrans) : sans lui, les garde-fous C1 ne sont pas utilisables par un non-initié.
4. **C7** (qualification sur Docker/VM), puis **C8** (licence, guide utilisateur, `CHANGELOG`, version 0.2.0).

## 8. PR à relire, dans l'ordre recommandé

1. [#1 — C0 : fondations](https://github.com/pauldjeuda/DFR/pull/1)
2. [#2 — C1 : garde-fous (relecture attentive de `dfr/daemon.py`)](https://github.com/pauldjeuda/DFR/pull/2)
3. [#3 — C2 : vecteurs de versions](https://github.com/pauldjeuda/DFR/pull/3)
