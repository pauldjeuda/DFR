# Rapport de préparation à la production — DFR (état d'avancement)

**Ce rapport est volontairement honnête : la mission complète (C0 à C8) n'est PAS terminée.** Sept chantiers sur neuf
sont livrés et prouvés (C0 à C5). C6 est livré avec des écarts de rendu assumés (voir ci-dessous) ; C7 est livré **partiellement** (voir `docs/qualification.md` : seuils mémoire/CPU non tenus, 4 scénarios et la matrice de distributions non exécutés) ; C8 n'est pas commencé. DFR n'est donc **pas** encore
« installable en un seul `.deb` par un non-initié » : le produit fini décrit dans la mission n'existe pas à ce jour.

## 1. Chantiers → PR → état → preuves

| Chantier | PR | État | Preuves |
|---|---|---|---|
| C0 Fondations | [#1](https://github.com/pauldjeuda/DFR/pull/1) | **Livré** (CI de conteneurs non vérifiée ici) | 42 → 49 tests ; suite verte Python 3.10 (Flask 2.0.1) / 3.11 / 3.12 / 3.13 ; migration v0.1.0 → schéma testée ; test de concurrence SQLite |
| C1 Garde-fous | [#2](https://github.com/pauldjeuda/DFR/pull/2) (base : #1) | **Livré** (unitaire + simulation en processus + démon réel ; conteneurs non vérifiés) | 80 tests ; `docs/securite-des-donnees.md` |
| C2 Vecteurs de versions | [#3](https://github.com/pauldjeuda/DFR/pull/3) (base : #2) | **Livré** (idem) | 298 tests, dont 200 graines de convergence 2–5 nœuds, horloges ±1 h |
| C3 Transport TLS mutuel | [#4](https://github.com/pauldjeuda/DFR/pull/4) (base : #3) | **Livré** (unitaire + 3 nœuds réels en processus sur TLS ; conteneurs non vérifiés) | 350 tests (Python 3.10/3.12/3.13), `docs/performance.md`, `docs/protocole-reseau.md` ; SSH/rsync supprimés |
| C4 Découverte et appairage | [#5](https://github.com/pauldjeuda/DFR/pull/5) (base : #4) | **Livré** (unitaire + 2 vrais démons ; réseau multicast réel non vérifié) | 369 tests ; SPAKE2 P-256, `docs/protocole-reseau.md` |
| C5 Installation zéro configuration | [#6](https://github.com/pauldjeuda/DFR/pull/6) (base : #5) | **Livré** (paquet construit, installé, réinstallé et purgé pour de vrai sur Ubuntu 24.04 ; sans systemd actif) | `docs/architecture-decisions.md` (C5) |
| C6 Interface web (14 écrans) et API | [#7](https://github.com/pauldjeuda/DFR/pull/7) (base : #6) | **Livré avec écarts** : 14 écrans, API, protections ; seuil de régression visuelle cible (4,0) **non atteint** sur aucun écran | 455 tests unitaires (3.13), 78 sur 3.10 ; 4 tests e2e (Playwright + axe-core : 0 violation) ; `docs/ui-ecarts-design.md` |
| C7 Qualification pannes/charge/distributions | [#8](https://github.com/pauldjeuda/DFR/pull/8) (base : #7) | **Livré partiellement** : 10 des 14 scénarios exécutés (processus réels, Ubuntu 24.04 seulement) ; **non exécutés** : 9 (systemd), 10 (mise à niveau), 13 (parcours Playwright 2 conteneurs), 14 (groupe `dfr`) et la matrice 4 distributions (pas de démon Docker). **Seuils mémoire (72–78 Mio pour < 50) et CPU au repos (14 % pour < 2 %) à 10 000 fichiers NON tenus** (inchangés) | `docs/qualification.md`, `docs/performance.md` ; 2 défauts réels corrigés (appairage consécutif, inventaire > 1 Mio) + message « disque plein » ; 1 limite connue ouverte (suppression dans la seconde suivant l'arrivée d'un fichier) |
| C8 Conformité, documentation, release | — | **Non commencé** (licence non fournie) | — |

Les PR sont **empilées** : #2 repose sur #1, #3 sur #2. Aucune n'a été fusionnée, aucun tag n'a été créé.

## 2. Exigences F1–F15 et seuils

Voir `docs/exigences-trace.md` (maintenu au fil des chantiers). Résumé :

| Élément | Résultat |
|---|---|
| F6 (conflits, perdant conservé), F9 (intégrité SHA-256) | **Couverts par des tests unitaires/simulation** |
| F1, F2, F4, F5, F7, F11, F12, F14, F15 | Partiellement couverts (tests existants de v0.1.0 + simulation) |
| F3 (delta), F8 (clés SSH → TLS) | **Couverts** (C3) : ≈ 1,0 Mio transféré pour 1 Gio avec 1 Mio modifié ; TLS mutuel testé en négatif |
| F10 (systemd) | Configuré (`Restart=always`), **non éprouvé** (aucun systemd actif ici ; C7) |
| F13 (alertes) | Notifications de bureau livrées (C5) ; écran d'alertes en C6 |
| Latence < 2 s / < 5 s | **Tenue** (médiane 0,25 s, max 0,28 s) |
| CPU < 2 %, mémoire < 50 Mo à 10 000 fichiers | **Mesurés en C7 : NON tenus** (14 % et 72–78 Mio). Aucun seuil n'a été modifié ; correctifs proposés dans `docs/performance.md`. |
| Couverture | 52 % au départ → **80 %** global (`dfr/net` 87–100 %, `transport.py` 92 %, `daemon.py` ≈ 67 %) (cible du projet : ≥ 85 % hors `webserver.py` : **non atteinte**, surtout `daemon.py`, `watcher.py`, `service.py`) |

## 3. Écrans du design (01–14)

Le paquet `design/` est copié dans le dépôt (sans `_source-conception/`). **Aucun des 14 écrans n'est implémenté** ;
aucune régression visuelle ni mesure d'accessibilité n'a été faite. Les états exposés par C1 (`dfr-ctl status|safety`)
suivent le format prévu pour `GET /api/status` et `GET /api/safety` (C6), afin d'éviter de refaire l'interface.

## 4. Écarts connus, risques résiduels, éléments non vérifiés

**Écarts avec la mission**
* Le produit n'est pas encore installable sans configuration : l'appairage existe en ligne de commande (`dfr-ctl pair-start` / `pair-join`), l'assistant graphique relève de C6 ; le `.deb` n'a **pas** été reconstruit ni
  installé ici (écarts E5, E13, E14 de l'état des lieux).
* Messages de commit de C0 en français alors que l'historique est en anglais ; les suivants sont en anglais.
* Non ajouté : `LICENSE` / `debian/copyright` (le champ licence de la mission était vide ; un gabarit `TODO-LICENCE`
  aurait dû être créé en C8, non fait).

**Risques résiduels connus**
* Écrasement d'une modification locale pas encore vue du démon : **fermé par C3** (dépôt refusé `busy` si le disque
  diffère de l'index) ; il reste une fenêtre de quelques millisecondes entre la vérification et le `rename` final.
* Delta par blocs fixes de 1 Mio : une insertion au milieu d'un gros fichier retransfère la suite du fichier ; plus lent
  que rsync sur boucle locale (voir `docs/performance.md`).
* Aucune limitation de débit ni de protection contre l'épuisement de connexions authentifiées au-delà de 64 connexions simultanées.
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
* Mesures de performance : un seul passage, une seule distribution, boucle locale (voir `docs/performance.md`).
* C7 : scénarios 9, 10, 13, 14 et matrice Debian 12/13 × Ubuntu 22.04/24.04 (`tests/integration/run-matrix.sh`, job CI manuel `qualification`) **jamais exécutés**.
* Anciens scénarios SSH/rsync : supprimés et remplacés en C7 par `tests/qualification/` (jamais lancés sous Docker). La CI
  `package` a été adaptée (dépendance `python3-cryptography`, plus de `dfr-setup-ssh`) mais n'a pas été exécutée.
* Comparaison de performance avec l'ancien transport : partiellement estimée (appels SSH par fichier extrapolés), voir `docs/performance.md`.
* Pare-feu : le port TCP 7420 doit être ouvert entre nœuds ; DFR ne modifie jamais le pare-feu (détection : C4).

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
* **Mettre à niveau tous les nœuds ensemble** : depuis C3 le transport est TLS ; un nœud v0.1.0 (SSH/rsync) ne peut plus
  joindre les autres (aucune passerelle). Chaque nœud génère son identité TLS au premier démarrage ; les certificats sont
  à échanger (`dfr-ctl identity` / `trust`) jusqu'à C4. Le paquet ne dépend plus de `rsync`/`openssh-*` ; l'utilisateur
  système `dfr` passe à `nologin`.
* La mise à niveau par `apt install ./dfr_*.deb` n'a pas été exécutée dans cet environnement.

## 7. Prochaines étapes recommandées (ordre de travail)

1. ~~C3~~ livré.
2. ~~C4~~ et ~~C5~~ livrés.
3. ~~C6~~ livré (avec écarts de rendu à reprendre avec un designer).
4. **C7** (qualification sur Docker/VM), puis **C8** (licence, guide utilisateur, `CHANGELOG`, version 0.2.0).

## 8. PR à relire, dans l'ordre recommandé

1. [#1 — C0 : fondations](https://github.com/pauldjeuda/DFR/pull/1)
2. [#2 — C1 : garde-fous (relecture attentive de `dfr/daemon.py`)](https://github.com/pauldjeuda/DFR/pull/2)
3. [#3 — C2 : vecteurs de versions](https://github.com/pauldjeuda/DFR/pull/3)
4. [#4 — C3 : transport TLS 1.3 mutuel](https://github.com/pauldjeuda/DFR/pull/4) (base : `feat/c2-vecteurs-de-versions`)

**C4 — points d'attention** : SPAKE2 est implémenté ici en Python pur (points M et N dérivés par hachage vers la courbe,
pas les constantes de la RFC 9382) : **non audité par un tiers**, à faire relire avant diffusion. Le multicast UDP n'a été
testé qu'en unicast sur boucle locale (le sandbox n'a pas de second hôte) ; le pare-feu n'a été testé qu'en simulation de
délais. Un client qui envoie du bruit sur le port d'appairage peut consommer les 5 essais (déni de service local
limité à 5 minutes). Le code est visible de qui voit l'écran de la machine hôte : c'est voulu.
5. [#5 — C4 : découverte et appairage](https://github.com/pauldjeuda/DFR/pull/5) (base : C3)

**C5 — ce qui a réellement été exécuté / non vérifié** : le `.deb` a été construit, `lintian` lancé (seule erreur : `no-copyright-file`,
attendu tant que la licence n'est pas choisie ; avertissements de pages de manuel, C8), puis **installé, réinstallé avec
configuration modifiée, et purgé** dans le conteneur de travail (Ubuntu 24.04) : compte `nologin`, groupe, droits `2775`,
configuration créée puis conservée, comptes humains ajoutés au groupe, fichier utilisateur conservé après purge. Le démon a été
lancé à la main sous le compte `dfr` (socket, certificats, appairage ouvert). **Non vérifié** : démarrage/redémarrage réels
par systemd, `systemd-analyze security` (pas de systemd en cours d'exécution ; seule `systemd-analyze verify` a été utilisée),
double-clic dans un gestionnaire de paquets graphique, `dfr-open`/`dfr-notify` dans une vraie session de bureau, Debian 12/13 et
Ubuntu 22.04, mise à niveau depuis une vraie v0.1.0 (état SSH). Limite : un compte créé après l'installation n'est pas dans le
groupe `dfr`. Le seul fichier dont la présence n'est pas testée par la CI est la purge avec le service en cours d'exécution
(le compte n'est alors pas supprimé : `prerm` arrête normalement le service sous systemd).
6. [#6 — C5 : paquet sans configuration](https://github.com/pauldjeuda/DFR/pull/6) (base : C4)
7. [#7 — C6 : interface web](https://github.com/pauldjeuda/DFR/pull/7) (base : C5)

**C6 — ce qui a réellement été exécuté / non vérifié** : 14 écrans servis par Flask, API sous `/api`, protections (Host, Origin,
`Sec-Fetch-Site`, jeton CSRF, CSP) avec tests négatifs ; tests unitaires (`test_c6_web.py`, 72 tests) ; e2e Playwright (Chromium) sur les
14 écrans avec **données de démonstration et démon simulé** : axe-core 0 violation, cibles ≥ 44 px, focus visible, aucune ressource externe,
aucune erreur de console, aucun jargon. **Régression visuelle : seuil cible 4,0 non atteint** (écarts de 4,7 à 25,8 selon l'écran,
tableau dans `docs/ui-ecarts-design.md`) ; le seuil n'a pas été modifié, on a seulement figé les écarts mesurés pour détecter une dégradation.
**Non vérifié** : l'interface contre un vrai démon et deux machines (seulement un double du démon), lecteur d'écran réel, Firefox/Safari
(Chromium seul), gunicorn en charge, téléversement de très gros fichiers, `network_access` activé de bout en bout (redémarrage réel des services),
la CI du job e2e (non exécutée ici). Limites : colonne « Par » de l'activité approximative, pas de débit par appareil, SSE limité à 3 onglets
par instance. Couverture globale 80 % (cible 85 % **non atteinte** : `watcher`, `service`, `web` pèsent le plus).
