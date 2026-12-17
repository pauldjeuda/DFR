# Rapport de préparation à la production — DFR 0.2.0

*Rédigé le 2026-12-16, à la fin des chantiers C0 à C8.* **Verdict honnête : les neuf chantiers sont livrés sous forme de PR, mais
DFR n'est PAS qualifié pour la production.** Les PR ne sont pas fusionnées, aucun tag n'est créé, la licence (MIT, Paul DJEUDA) vient d'être ajoutée à la demande du propriétaire,
deux seuils de performance ne sont pas tenus (la perte de suppression a été corrigée ensuite, PR #10), la matrice Debian 12/13 n'a jamais été exécutée ; Ubuntu 22.04/24.04 et systemd ont, eux, été essayés en conteneur le 2026-12-17. Une CI verte ne vaut pas qualification.

## 1. Chantiers → PR → état → preuves

| Chantier | PR | État | Preuves |
|---|---|---|---|
| C0 Fondations | [#1](https://github.com/pauldjeuda/DFR/pull/1) | **Livré** | 49 tests ; migration v0.1.0 → schéma ; test de concurrence SQLite |
| C1 Garde-fous | [#2](https://github.com/pauldjeuda/DFR/pull/2) (base #1) | **Livré** | 80 tests ; `docs/securite-des-donnees.md` |
| C2 Vecteurs de versions | [#3](https://github.com/pauldjeuda/DFR/pull/3) (base #2) | **Livré** | 298 tests dont 200 graines de convergence, horloges ±1 h |
| C3 Transport TLS 1.3 mutuel | [#4](https://github.com/pauldjeuda/DFR/pull/4) (base #3) | **Livré** | 350 tests ; `docs/protocole-reseau.md`, `docs/performance.md` ; SSH/rsync supprimés |
| C4 Découverte et appairage | [#5](https://github.com/pauldjeuda/DFR/pull/5) (base #4) | **Livré** (SPAKE2 non audité ; multicast non testé sur un vrai réseau) | 369 tests ; `docs/appairage.md` |
| C5 Installation zéro configuration | [#6](https://github.com/pauldjeuda/DFR/pull/6) (base #5) | **Livré** (`.deb` installé/réinstallé/purgé sur Ubuntu 24.04, sans systemd actif) | `docs/architecture-decisions.md`, `docs/installation.md` |
| C6 Interface web (14 écrans) | [#7](https://github.com/pauldjeuda/DFR/pull/7) (base #6) | **Livré avec écarts** : seuil visuel 4,0 atteint sur **aucun** écran | 455 tests ; e2e Playwright, axe-core 0 violation ; `docs/ui-ecarts-design.md` |
| C7 Qualification | [#8](https://github.com/pauldjeuda/DFR/pull/8) (base #7) | **Livré partiellement** : 10 scénarios sur 14 exécutés (Ubuntu 24.04), seuils mémoire et CPU **non tenus au moment de la PR #8** (tenus après la PR #11, voir ci-dessous) | `docs/qualification.md`, `docs/performance.md` ; 3 défauts réels corrigés |
| C8 Conformité, documentation, release | PR #9 (base #8) | **Livré avec réserve** : licence MIT ajoutée (propriétaire : Paul DJEUDA) ; tag non créé | `CHANGELOG.md`, 6 documents français, 5 pages de manuel, `debian/copyright`, version 0.2.0 |

Les PR sont **empilées** (chacune repose sur la précédente). Aucune n'est fusionnée.

## 2. Exigences F1–F15

Détail et tests : `docs/exigences-trace.md`.

| ID | Exigence | État |
|---|---|---|
| F1 | Détection création/modification/suppression/renommage | **Couvert** en processus réels (qualification 1) ; limite : suppression < 1 s après arrivée (voir §4) |
| F2 | Réplication vers tous les pairs | **Couvert** (3 démons réels, TLS) |
| F3 | Transfert différentiel | **Couvert** (≈ 1 Mio pour 1 Gio modifié de 1 Mio ; blocs fixes) |
| F4 | Multi-maître bidirectionnel | **Couvert** (qualification 4 : rattrapage dans les deux sens) |
| F5 | Push temps réel + réconciliation | **Couvert** ; coût CPU de la réconciliation trop élevé à 10 000 fichiers |
| F6 | Conflit : perdant conservé | **Couvert** (unitaire, 200 graines) |
| F7 | Journalisation | **Couvert** ; colonne « Par » approximative |
| F8 | Authentification par clés, compte dédié | **Couvert** (TLS 1.3 mutuel, tests négatifs) ; remplace SSH |
| F9 | Intégrité SHA-256 | **Couvert** (corruption en transit détectée et retransmise) |
| F10 | Redémarrage automatique systemd | **Éprouvé en conteneur systemd (Ubuntu 24.04)** : relance en 4 s après 3 `kill -9` ; redémarrage de la machine non vérifié |
| F11 | Interface web (état, logs, pause, resync) | **Couvert** (14 écrans, écarts de rendu) |
| F12 | Installation par `.deb` | **Éprouvé sur Ubuntu 22.04 et 24.04** (conteneurs : installation, suite de qualification, mise à jour, purge) ; Debian 12/13 **non vérifié** (réseau) |
| F13 | Alertes en cas d'échec | **Partiel** : notifications de bureau non essayées dans une vraie session |
| F14 | Export CSV/JSON, filtres | **Couvert** |
| F15 | Configuration depuis l'interface | **Couvert** |

Seuils chiffrés : latence < 2 s / < 5 s **tenue** (médiane 0,25 s). Mémoire et CPU à 10 000 fichiers : **NON tenus** à la PR #8
(70–78 Mio de RSS, ≈ 14 %) ; **après la PR #11** : CPU au repos 0,4–0,5 % (**tenu**, 3 mesures) et mémoire privée 33–48 Mio
(**tenue, marge faible** : un essai à 53 Mio sur un nœud). Le propriétaire a précisé que « 50 Mo » s'entend en mémoire privée.
**Aucun seuil n'a été modifié** ; mesures dans `docs/performance.md`.
Couverture unitaire : **87 %** sur `dfr/` (503 tests, instructions ; les branches ne sont pas mesurées) ; cible du projet 85 % **atteinte** (81 % avant la PR #13). Les modules les moins couverts restent `daemon.py` (70 % : boucle principale `run()` et réconciliation, exercées par la suite de qualification mais pas comptées ici) et `web.py` (79 %).

## 3. Écrans du design 01–14

Détail des écarts : `docs/ui-ecarts-design.md`. Écart visuel = distance mesurée (cible 4,0, **jamais atteinte**) ; accessibilité axe-core : 0 violation partout.

| # | Écran | Implémenté | Écart visuel | Écart de comportement principal |
|---|---|---|---|---|
| 01 | Accueil | oui | 13,3 | une courbe au lieu de deux |
| 02 | Appareils | oui | 8,3 | pas de débit/file par appareil |
| 03 | Fichiers | oui | 9,9 | tri dossiers puis fichiers |
| 04 | Activité | oui | 4,7 | colonne « Par » = profil local |
| 05 | Conflits | oui | 9,0 | pas d'extrait de contenu |
| 06 | Sécurité | oui | 5,4 | corbeille sans « supprimé depuis » |
| 07 | Ajouter un appareil | oui | 15,7 | code saisi (SPAKE2) au lieu d'une comparaison |
| 08 | Suppression massive | oui | 14,6 | liste limitée à 10 fichiers |
| 09 | Bienvenue / profil | oui | 9,7–11,1 | — |
| 10 | Assistant : dossier | oui | 9,7–11,1 | — |
| 11 | Assistant : appareils | oui | 9,7–11,1 | — |
| 12 | Profil | oui | 14,5 | langue verrouillée sur le français |
| 13 | Paramètres | oui | 9,2 | pas de liste de fichiers ignorés ; port réel 7420 |
| 14 | États | oui | 25,8 | composants réorganisés |

## 4. Écarts connus, risques résiduels, éléments non vérifiés

**Écarts avec la mission**
* **Licence** : MIT, © 2026 Paul DJEUDA (`LICENSE`, `packaging/debian/copyright`, `pyproject.toml`), choisie par le propriétaire.
  Non vérifié : l'accord de tiers éventuels (employeur, autres contributeurs) sur ce choix.
* Régression visuelle sous la cible (voir §3). La couverture (87 %) atteint la cible depuis la PR #13.
* Messages de commit de C0 en français ; les suivants en anglais.

**Risques résiduels**
* **Pas de mot de passe** (décision produit) : toute personne qui utilise la session de la machine peut administrer DFR et
  voir/restaurer/supprimer des fichiers ; protections Host/Origin/CSRF contre les sites tiers seulement.
* **Suppression perdue** : **corrigée** dans la PR #10 (8 échecs sur 20 avant, 0 sur 30 après, banc en processus réels ; `docs/qualification.md` §4). Résidu : 0 échec sur 30 n'est pas une preuve d'absence ; supprimer le **seul** fichier du dossier vide la racine et DFR le restaure (protection C1, voulue).
* **Coût à grande échelle** : réconciliation complète toutes les 300 s ; CPU ≈ 14 % et mémoire ≈ 75 Mio à 10 000 fichiers.
* **SPAKE2 maison, non audité** ; multicast non testé en réseau réel ; un bruiteur peut bloquer l'appairage 5 minutes.
* Delta par blocs fixes de 1 Mio : une insertion au milieu retransfère la suite du fichier.
* Pas de limitation de débit ni protection contre l'épuisement de connexions au-delà de 64.
* L'état « disque plein » n'est pas montré dans l'interface.
* La réplication n'est pas une sauvegarde : une suppression volontaire se propage (garde-fous de masse seulement).

**Non vérifié (à ne pas présenter comme acquis)**
* Debian 12, Debian 13, Ubuntu 22.04 en vrai (seuls les tests unitaires y tournent en CI, **jamais exécutés ici**) ; `run-matrix.sh`, `Dockerfile` et le job CI manuel `qualification` jamais lancés.
* Scénario 13 réussi en conteneurs mais partiel (voir `docs/qualification.md`) : pas de vrai bureau (double-clic sur le `.deb`, icône de menu, notifications), découverte automatique non testée entre conteneurs ; Debian 12/13 ; redémarrage complet d'une machine sous systemd ; scénarios 6 en processus réels (horloge décalée) ; vraie coupure réseau (seul un pair figé a été simulé).
* Démarrage/redémarrage réels par systemd, `systemd-analyze security`, double-clic dans un gestionnaire graphique, `dfr-open`/`dfr-notify` dans une vraie session, lecteur d'écran, Firefox/Safari, gunicorn en charge.
* Mise à niveau depuis une vraie installation v0.1.0 ; réseau réel (latence, perte), disque rotatif, 5 nœuds.
* Mesures : un seul passage, une seule machine.

## 5. Décisions que le propriétaire doit prendre

1. ~~Licence du code~~ : **tranchée** (MIT, Paul DJEUDA), appliquée dans `LICENSE`, `packaging/debian/copyright`, `pyproject.toml`.
2. **Publication du tag `v0.2.0`** : non créé ; à créer après fusion des PR (la CI construit alors la release).
3. **Politique de rétention** : tombstones 7 jours et acquittement, pair « périmé » après 30 jours, corbeille 7 jours, `percent_min_files = 10`.
4. **Seuils mémoire (50 Mo) et CPU (2 %)** : les relever (≈ 100 Mio / à définir) ou financer le chantier d'optimisation (réconciliation par empreintes d'arbre).
5. Fusion des PR : dans l'ordre §7, ou PR indépendantes sur la branche par défaut.
6. Lancer la matrice sur Debian 12/13 (hôte avec accès à `deb.debian.org`) et faire essayer le parcours par une vraie personne sur deux vrais ordinateurs de bureau.
7. Faire auditer SPAKE2 avant diffusion large ; trancher l'absence de mot de passe pour des machines partagées.

## 6. Mise à niveau depuis la v0.1.0

Procédure complète : `docs/installation.md` (§ « Mise à jour depuis la v0.1.0 »). En bref : sauvegarde indépendante et de `state.db` ;
installer la 0.2.0 sur **tous** les nœuds ensemble (SSH/rsync supprimés : une 0.1.0 ne peut plus parler à une 0.2.0) ; `state.db` est
migré sans perte (testé en unitaire) ; **réappairer** les appareils par code ; un dossier partagé vide alors que la base connaît des
fichiers est refusé (`root_unavailable`, voulu). **La mise à niveau par `apt install ./dfr_*.deb` depuis une vraie v0.1.0 n'a jamais été exécutée.**

## 7. Ordre de relecture et de fusion des PR

1. [#1 — C0 fondations](https://github.com/pauldjeuda/DFR/pull/1)
2. [#2 — C1 garde-fous](https://github.com/pauldjeuda/DFR/pull/2) (relecture attentive de `dfr/daemon.py`)
3. [#3 — C2 vecteurs de versions](https://github.com/pauldjeuda/DFR/pull/3)
4. [#4 — C3 transport TLS 1.3 mutuel](https://github.com/pauldjeuda/DFR/pull/4)
5. [#5 — C4 découverte et appairage](https://github.com/pauldjeuda/DFR/pull/5)
6. [#6 — C5 paquet sans configuration](https://github.com/pauldjeuda/DFR/pull/6)
7. [#7 — C6 interface web](https://github.com/pauldjeuda/DFR/pull/7)
8. [#8 — C7 qualification](https://github.com/pauldjeuda/DFR/pull/8)
9. [PR C8 — conformité, documentation, release](https://github.com/pauldjeuda/DFR/pull/9)
10. [PR #10 — correctif : suppression perdue après réception](https://github.com/pauldjeuda/DFR/pull/10)
11. PR #11 — optimisation de la réconciliation (CPU au repos 14,5 → 0,5 % ; mémoire privée 33–48 Mio ; test_01c passe)
12. PR #12 — correctif : `dfr-web` ne démarrait pas sous systemd (2 défauts) + scénarios 9, 10, 13, 14 et matrice Ubuntu
13. PR #13 — couverture des tests unitaires 81 % → 87 % (inotify réel, `dfrd`, socket de contrôle, notifications, pare-feu, chemins sûrs, conflits)

## Annexe : notes détaillées par chantier (conservées de l'historique du rapport)

**C4 — points d'attention** : SPAKE2 est implémenté ici en Python pur (points M et N dérivés par hachage vers la courbe,
pas les constantes de la RFC 9382) : **non audité par un tiers**, à faire relire avant diffusion. Le multicast UDP n'a été
testé qu'en unicast sur boucle locale (le sandbox n'a pas de second hôte) ; le pare-feu n'a été testé qu'en simulation de
délais. Un client qui envoie du bruit sur le port d'appairage peut consommer les 5 essais (déni de service local
limité à 5 minutes). Le code est visible de qui voit l'écran de la machine hôte : c'est voulu.

**C5 — ce qui a réellement été exécuté / non vérifié** : le `.deb` a été construit, `lintian` lancé (seule erreur : `no-copyright-file`,
aujourd'hui résolu par `debian/copyright` ; avertissements de pages de manuel, C8), puis **installé, réinstallé avec
configuration modifiée, et purgé** dans le conteneur de travail (Ubuntu 24.04) : compte `nologin`, groupe, droits `2775`,
configuration créée puis conservée, comptes humains ajoutés au groupe, fichier utilisateur conservé après purge. Le démon a été
lancé à la main sous le compte `dfr` (socket, certificats, appairage ouvert). **Non vérifié** : démarrage/redémarrage réels
par systemd, `systemd-analyze security` (pas de systemd en cours d'exécution ; seule `systemd-analyze verify` a été utilisée),
double-clic dans un gestionnaire de paquets graphique, `dfr-open`/`dfr-notify` dans une vraie session de bureau, Debian 12/13 et
Ubuntu 22.04, mise à niveau depuis une vraie v0.1.0 (état SSH). Limite : un compte créé après l'installation n'est pas dans le
groupe `dfr`. Le seul fichier dont la présence n'est pas testée par la CI est la purge avec le service en cours d'exécution
(le compte n'est alors pas supprimé : `prerm` arrête normalement le service sous systemd).

**C6 — ce qui a réellement été exécuté / non vérifié** : 14 écrans servis par Flask, API sous `/api`, protections (Host, Origin,
`Sec-Fetch-Site`, jeton CSRF, CSP) avec tests négatifs ; tests unitaires (`test_c6_web.py`, 72 tests) ; e2e Playwright (Chromium) sur les
14 écrans avec **données de démonstration et démon simulé** : axe-core 0 violation, cibles ≥ 44 px, focus visible, aucune ressource externe,
aucune erreur de console, aucun jargon. **Régression visuelle : seuil cible 4,0 non atteint** (écarts de 4,7 à 25,8 selon l'écran,
tableau dans `docs/ui-ecarts-design.md`) ; le seuil n'a pas été modifié, on a seulement figé les écarts mesurés pour détecter une dégradation.
**Non vérifié** : l'interface contre un vrai démon et deux machines (seulement un double du démon), lecteur d'écran réel, Firefox/Safari
(Chromium seul), gunicorn en charge, téléversement de très gros fichiers, `network_access` activé de bout en bout (redémarrage réel des services),
la CI du job e2e (non exécutée ici). Limites : colonne « Par » de l'activité approximative, pas de débit par appareil, SSE limité à 3 onglets
par instance. Couverture globale 87 % depuis la PR #13 (cible 85 % atteinte ; elle était de 80 % ici).
