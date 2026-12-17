# DFR — Spécification du design v1

Public : personnes **non techniques** (pas de ligne de commande), sur Debian/Ubuntu avec un navigateur. Langue : français uniquement. Pas de compte ni de mot de passe : un **profil** (nom, couleur) sert seulement à savoir « qui a fait quoi ».

## 1. Jetons

**Couleurs**
| Jeton | Valeur | Usage |
|---|---|---|
| `--bg` | `radial-gradient(120% 90% at 15% 0%, #F3F3F1 0%, #E4E5E2 65%)` | fond de page |
| `--card` | `#EFEFED` + bordure `1px solid rgba(255,255,255,.85)` | cartes |
| `--card-selected` | `#D6E6DC` (ou `#DCE9E1`) | carte/ligne sélectionnée |
| `--sage` | `linear-gradient(165deg,#93B8A5,#7BA48F)` | panneaux verts |
| `--ink` | `#14201A` | texte principal |
| `--ink-2` | `#4F5A54` | texte secondaire |
| `--on-sage` | `#0F2218` / `#1F3A2C` | texte sur panneau vert |
| `--btn` | `#131513` | bouton principal (pilule) |
| `--ok` / `--ok-bg` | `#1F6B47` / `#DCEBE2` | succès |
| `--warn` / `--warn-bg` | `#8A4B06` / `#F6E7CF` | attention |
| `--danger` / `--danger-bg` | `#A3231B` / `#F6DAD7` | erreur, action destructrice |
| `--line` | `#D4D6D1` / `#E0E1DD` | bordures, séparateurs |
Couleurs de profil proposées : `#14201A`, `#2F6F54`, `#3D6B8C`, `#8A4B06`, `#7A4B7A`.

**Typographie** : Manrope 400/500/600/700 (texte, titres) ; DotGothic16 400 uniquement pour les **chiffres d'affichage** (jauge, statistiques, code d'appairage, empreinte). Titre de page 28/600 ; titre de carte 17–18/700 ; texte 14 ; aide 12–13. Interligne 1,5 pour les paragraphes.

**Formes** : cartes rayon 22–26 ; panneaux verts 30 ; boutons pilule (rayon = demi-hauteur) hauteur 48 (44 en secondaire) ; ombre `0 8px 24px rgba(30,40,35,.05)` ; panneau vert `0 14px 34px rgba(60,100,80,.22)`.

**Jauge** : cercle pointillé SVG (r=143, `stroke-dasharray: .1 7.4`, trait `#2F5B45`) + disque dégradé radial `#D4E7DB → #A5C6B3`, valeur en DotGothic16.

## 2. Gabarit

Fenêtre ≥ 1100 px : rail gauche 96 px (logo, 6 entrées 68×60 : Accueil, Appareils, Fichiers, Activité, Conflits, Sécurité ; en bas : Paramètres, avatar de profil), contenu à droite. Entrée active : pilule noire. Sous 1100 px, le contenu passe en une colonne (flex-wrap). Pas de rail dans l'assistant de démarrage (écran partagé hero vert / carte formulaire).

## 3. Règles d'accessibilité (obligatoires)
- Un état n'est **jamais** signalé par la couleur seule : toujours icône + texte (puces « Terminé », « À revoir », « Hors ligne »…).
- Cibles tactiles/cliquables ≥ 44 px. Focus visible (contour 2 px `--ink`).
- Contraste texte ≥ 4,5:1. Interrupteurs : `role="switch"` + `aria-checked`. Alertes : `role="alert"` ; états : `role="status"`. Étapes : `<ol>` avec `aria-current="step"`.
- Tableaux : `<th scope>` ; au besoin défilement horizontal, jamais de texte tronqué sans alternative.
- Aucune police ni ressource externe (application hors ligne).

## 4. Écrans → fonctionnalité → API

| # | Fichier | Rôle | Données / actions | API (voir prompt) |
|---|---|---|---|---|
| 01 | `01-accueil` | Tableau de bord | 5 statistiques, appareils, jauge de sync, graphe 24 h, derniers transferts, pause/reprise | `GET /api/status`, `POST /api/sync/pause|resume`, `GET /api/events` (SSE) |
| 02 | `02-appareils` | Appareils appairés | cartes (en ligne / absent / à vérifier), renommer, mettre en pause, révoquer ; panneau Réseau local (+ avertissement pare-feu) | `GET /api/devices`, `POST /api/devices/{id}/pause|resume|revoke`, `PUT /api/devices/{id}` |
| 03 | `03-fichiers` | Fichiers partagés | navigation, recherche, état de sync par fichier, détail + versions, télécharger, restaurer, nouveau dossier, importer | `GET /api/files`, `GET /api/files/{path}/versions`, `POST /api/files/restore` |
| 04 | `04-activite` | Journal | filtres (recherche, période, appareil, type, niveau), pagination, export CSV/JSON, colonne « Par » = nom de profil | `GET /api/logs`, `GET /api/logs/export?format=csv|json` |
| 05 | `05-conflits` | Conflits | comparaison A/B, garder A, B ou les deux, appliquer | `GET /api/conflicts`, `POST /api/conflicts/{id}/resolve` (`a|b|both`) |
| 06 | `06-securite` | Sécurité des données | alerte suppressions en attente, indicateurs, corbeille, restaurer, rappel « réplication ≠ sauvegarde » | `GET /api/safety`, `GET /api/trash`, `POST /api/trash/restore` |
| 07 | `07-appairage` | Ajouter un appareil | étapes, code à 6 chiffres à comparer, « identiques / différents » | `GET /api/pairing/candidates`, `POST /api/pairing/{id}/start|confirm|reject` |
| 08 | `08-suppression` | Confirmation de suppression massive | action sûre en avant : « Annuler et restaurer » ; autoriser = secondaire | `POST /api/safety/pending/{id}/confirm|cancel` |
| 09 | `09-bienvenue-profil` | Assistant 1/3 : profil | nom, couleur, note « pas de mot de passe » | `PUT /api/profile` |
| 10 | `10-assistant-dossier` | Assistant 2/3 | nom de l'ordinateur, dossier partagé (par défaut `/srv/dfr/data`, ou autre) | `PUT /api/settings`, `GET /api/fs/dirs` |
| 11 | `11-assistant-appareils` | Assistant 3/3 | appareils détectés, Connecter, Terminer / Passer | `GET /api/pairing/candidates` |
| 12 | `12-profil` | Mon profil | nom, couleur, langue, notifications, ouverture au démarrage, empreinte de l'ordinateur, réinitialiser | `GET/PUT /api/profile` |
| 13 | `13-parametres` | Paramètres | Général, Dossier partagé, Sécurité des données (seuils), Réseau (accès depuis un autre ordinateur **désactivé par défaut**), Avancé (diagnostic) | `GET/PUT /api/settings`, `GET /api/diagnostics` |
| 14 | `14-etats` | Bibliothèque d'états | service arrêté, dossier introuvable, pause, appareil injoignable, état vide, chargement, notifications | composants transverses |

## 5. États transverses à implémenter partout
Chargement (squelette), vide, erreur réseau/service, pause globale, dossier introuvable (aucune suppression propagée), appareil injoignable. Les notifications (toast) apparaissent en bas à gauche du contenu, 6 s, avec action.

## 6. Textes
Phrases courtes, sans jargon (« appareil », « dossier partagé », « versions conservées »). Ne jamais écrire « tombstone », « rsync », « SHA-256 », « fingerprint » dans l'interface : utiliser « empreinte » seulement dans Profil/Appairage. Toute action destructrice propose d'abord l'option sûre.
