# DFR — Paquet de design v1

Maquettes de l'interface de DFR (Distributed File Replicator), en français, **sans mot de passe** (profil seulement).

## Contenu

| Dossier / fichier | Rôle |
|---|---|
| `DESIGN.md` | **À lire en premier.** Jetons de design, composants, spécification de chaque écran, lien écran → fonctionnalité → API. |
| `ecrans/*.html` | 14 écrans en HTML/CSS statique, 1440×900. Ouvrez-les dans un navigateur : les liens relient les écrans entre eux. |
| `captures/*.png` | Rendu de référence de chaque écran (pour la comparaison visuelle). |
| `fonts/` | Manrope et DotGothic16 en local (licence OFL). Le logiciel fonctionne hors ligne : **ne jamais charger de police depuis Internet**. |
| `icones/dfr.svg` | Icône de l'application (à décliner en PNG 48/128/256 et en icône de lanceur). |
| `dfr.css` | Règles communes aux maquettes. |
| `_source-conception/` | Fichiers du canevas de conception d'origine. **À ignorer pour l'implémentation.** |

## Comment l'utiliser

1. Les maquettes disent **à quoi ça ressemble**. Le prompt dit **ce que ça fait**. En cas de conflit sur le comportement, le prompt gagne ; sur l'apparence, ce dossier gagne.
2. Les données affichées (Marie N., Bureau-DGI-01, 12 480 fichiers…) sont des exemples : elles doivent venir de l'API.
3. Reprendre les jetons de `DESIGN.md` dans une feuille de style unique (variables CSS), puis les gabarits Jinja écran par écran.
