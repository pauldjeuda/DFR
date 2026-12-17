# Journal des changements

Format inspiré de « Keep a Changelog ». Aucune version n'est publiée : le tag `v0.2.0` n'a **pas** été créé (décision du propriétaire).

## [0.2.0] — 2026-12-16 (non publiée)

### Corrigé
- Supprimer un dossier entier depuis l'application laissait ce dossier (vide) sur les autres machines (archivage en erreur sur `.dfr/versions/<dossier>`, parents notifiés avant leurs enfants).
- « Restaurer » ne proposait que le contenu actuel : les anciens contenus sont désormais conservés (`.dfr/history`, 10 par fichier).
- Un fichier importé depuis l'application n'était répliqué qu'à la réconciliation suivante (jusqu'à 5 min).

### Ajouté
- Écran Fichiers : boutons « Modifier » (éditeur de texte), « Renommer » et « Supprimer » (avec confirmation) pour un fichier, « Renommer ce dossier » et « Supprimer ce dossier ».

- Licence MIT (titulaire : Paul DJEUDA).
- Transport TLS 1.3 à authentification mutuelle ; identité d'un appareil = empreinte SHA-256 de son certificat.
- Appairage par code à 6 chiffres (SPAKE2), découverte des appareils du réseau local.
- Garde-fous : dossier partagé absent/vide/remplacé (`root_unavailable`), suppressions massives suspendues, appareils absents
  longtemps « à revoir », aucune résurrection silencieuse.
- Vecteurs de versions : un conflit réel conserve toujours la version perdante, restaurable ; indépendant des horloges.
- Installation par un seul `.deb` sans configuration ; icône « DFR », dossier `~/DFR`, notifications de bureau.
- Interface web en français (14 écrans) et son API locale ; pages de manuel (`dfr-ctl`, `dfrd`, `dfr-web`, `dfr-open`, `dfr-notify`).
- Suite de qualification sur vrais démons (`tests/qualification/`), job CI manuel.

### Modifié
- **Rupture** : SSH/rsync supprimés ; tous les appareils doivent passer en 0.2.0 ensemble (voir `docs/installation.md`).
- Le compte système `dfr` n'a plus de shell (`nologin`).
- La liste d'inventaire de réconciliation est paginée (1 500 entrées par page).

### Performance
- Réconciliation incrémentale : 0 `stat` par fichier au repos, opération réseau `digest` (empreinte d'arbre ; passage complet tous les 12 passages ; un pair ancien sans `digest` retombe sur l'inventaire complet), plus de commit inutile. 10 000 fichiers : convergence 625 → 94 s. CPU au repos 14,5 → 0,5 % (seuil 2 % tenu) ; mémoire privée 33–48 Mio (seuil 50 Mo, marge faible). Le seuil mémoire se mesure en mémoire **privée** (décision du propriétaire) ; voir `docs/performance.md`.

### Corrigé
- Supprimer un dossier entier depuis l'application laissait ce dossier (vide) sur les autres machines (archivage en erreur sur `.dfr/versions/<dossier>`, parents notifiés avant leurs enfants).
- **Interface web sous systemd** : `dfr-web` plantait au démarrage (`run() takes 0 positional arguments`) puis, une fois corrigé, ses workers gunicorn étaient tués par le filtre d'appels système de l'unité (SIGSYS sur `setgroups`). Découvert en lançant le `.deb` sous systemd (conteneur) ; corrigés (`dfr/webserver.py`, `SystemCallFilter=@setuid` dans l'unité) avec un test unitaire.
- Réconciliation : après un redémarrage du pair, une liaison réutilisée morte faisait retomber sur l'inventaire complet ; toutes les liaisons au repos sont maintenant fermées et une liaison neuve est ouverte.
- Suppression perdue : un fichier supprimé aussitôt après son arrivée pouvait réapparaître partout (3 causes ; 8 échecs sur 20 avant, 0 sur 30 après). Un fichier recréé après suppression n'est plus re-supprimé.
- Appairages consécutifs : « Address already in use ».
- Réconciliation impossible au-delà de ≈ 7 000 fichiers (trame de plus de 1 Mio).
- Disque plein chez le destinataire : message clair « espace disque insuffisant » au lieu d'une connexion coupée.
- `list` ne modifie plus l'état du pair interrogé.

### Limites connues
- À 10 000 fichiers : mémoire privée 33–48 Mio (marge faible, un essai à 53) et CPU au repos ≈ 0,5 % après le chantier perf ; seuils du projet 50 Mo et 2 %.
- Rendu visuel : écarts mesurés avec le design (`docs/ui-ecarts-design.md`).
- Voir `docs/rapport-production-readiness.md` pour la liste complète et les éléments non vérifiés.

## [0.1.0]
- Première version de développement (SSH/rsync).
