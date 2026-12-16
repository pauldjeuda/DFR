# État et feuille de route

## Présent dans le dépôt

- Démon de service, INI et SQLite.
- Surveillance récursive inotify avec debounce et réconciliation.
- Transport TLS 1.3 mutuel (C3) : push, pull, delta par blocs, reprise, vérification SHA-256.
- Tombstones, corbeille, sauvegarde des versions conflictuelles, restauration.
- Socket Unix et commandes `dfr-ctl` locales/distantes.
- API REST Flask, interface web, export JSON/CSV.
- Supervision locale, vérification de la liaison TLS en direct et gestion web des pairs déjà approuvés ; navigateur CRUD pour les fichiers et répertoires sous la racine partagée.
- Unités systemd, scripts de paquet Debian, CI et scénarios d'intégration.

## Validation en cours

- La CI construit, installe et purge le `.deb` dans Debian 12. Le maillage de trois conteneurs se lance manuellement sur Linux.
- La matrice [CI et qualification de production](ci-validation.md) suit les fonctionnalités et les scénarios du dossier de référence.
- La validation en VM des seuils de performance, des pannes système/disque, des mises à niveau et de la reprise systemd reste nécessaire.
- L'interface est réservée à localhost par défaut ; toute exposition réseau exige un proxy HTTPS authentifié.

Une CI verte valide les scénarios automatisés, mais ne qualifie pas encore à elle seule une version stable ou une installation de production.
