# Plan de fusion des PR #1 à #15 et étiquette `v0.2.0`

Les 15 PR forment **une pile linéaire** : chacune a pour base la branche de la précédente, la #1 a pour base `master`.
L'étiquette `v0.2.0` est posée sur la pointe de la pile (`feat/ui-file-actions`, PR #15). Elle reste valide si la pile est
fusionnée **avec des commits de fusion** (pas de « squash », pas de « rebase ») : les commits d'origine restent alors
ancêtres de `master`.

## Ordre et contrôles

| # | Branche | À vérifier après la fusion |
|---|---|---|
| 1–2 | `feat/c0-fondations`, `feat/c1-garde-fous` | `pytest tests/unit` ; `ruff check .` |
| 3–5 | vecteurs de versions, transport TLS, appairage | idem + `DFR_QUALIF=1 pytest tests/qualification` (conteneur) |
| 6 | `feat/c5-deb-zero-config` | `scripts/build-deb.sh` ; `lintian` ; `tests/integration/package_checks.sh` |
| 7–9 | interface, qualification, conformité/docs | `pytest tests/unit` ; relecture `docs/exigences-trace.md` |
| 10–11 | suppression perdue, performance | qualification complète ; seuils **non modifiés** |
| 12 | `fix/dfr-web-gunicorn-argv` | `tests/integration/systemd_checks.sh` |
| 13–15 | couverture, workflow, boutons | `tests/integration/workflow_crud.sh` (41/41) |

Procédure par PR : fusionner (commit de fusion), puis, si GitHub ne le fait pas seul, **changer la base de la PR suivante
vers `master`**, relancer les tests, et passer à la suivante. Arrêt dès qu'un contrôle échoue.

## Après la dernière fusion
1. `git diff v0.2.0 master` doit être vide (même arbre que la pointe de la pile).
2. Construire le `.deb` depuis `master` et refaire `workflow_crud.sh`.
3. Si `master` diffère de l'étiquette (autres commits, résolution de conflit), déplacer l'étiquette sur le commit de fusion final.

## Non vérifié à la date de ce plan
Debian 12/13 ; double-clic sur le `.deb` et menu sur un vrai bureau ; redémarrage complet ; découverte automatique entre
machines ; seuil de régression visuelle (4,0) non atteint ; SPAKE2 non audité ; marge de mémoire privée étroite (33–53 Mio
pour 50). Une CI verte ne vaut pas qualification de production.
