# Écarts entre l'interface livrée (C6) et le design v1

Référence : `design/DESIGN.md`, `design/ecrans/*.html`, `design/captures/*.png`. Le design gagne sur l'apparence, la spécification
fonctionnelle gagne sur le comportement. Chaque écart ci-dessous est **volontaire** et justifié ; ce qui n'est pas listé est
conforme (jetons de couleur, typographies locales, rail de 96 px, pilules, états icône + texte, cibles ≥ 44 px, focus 2 px, etc.).

## 1. Écarts de comportement (justifiés)

| Écran | Design | Livré | Pourquoi |
|---|---|---|---|
| 07 Ajouter un appareil | Comparer un code à 6 chiffres affiché des deux côtés (« identiques / différents ») | Un appareil **affiche** un code à 6 chiffres (valable 5 min, 5 essais, usage unique) ; l'autre le **saisit** | Le protocole d'appairage retenu en C4 est SPAKE2 avec code saisi : le code est le secret partagé, pas un condensé à comparer. La comparaison visuelle ne protège pas contre un attaquant qui répond le premier ; la saisie oui. L'ordre des étapes (choisir → code → terminé) est conservé. |
| 08 Suppression massive | Fenêtre modale sur Sécurité | Fenêtre modale (`<dialog>`) ouverte depuis Sécurité **ou** directement par `/suppression` | Conforme ; l'option sûre (« Annuler et restaurer ») reste la plus visible. La liste « Voir la liste complète » montre au plus les 10 premiers fichiers (l'API n'en renvoie pas plus). |
| 13 Paramètres | Barre « Modifications non enregistrées » globale ; liste « Fichiers ignorés » ; champ « Démarrer avec l'ordinateur » | Boutons « Enregistrer » par section ; pas de liste de fichiers ignorés ; « Ouvrir au démarrage » dans **Mon profil** | Aucun réglage « fichiers ignorés » n'existe dans le démon : ne pas afficher une fonction absente. Un enregistrement par section évite d'appliquer sans le vouloir un réglage de sécurité modifié en passant. |
| 13 Paramètres | Port de synchronisation 22111 | Port réel (7420, TLS) | Le 22111 appartenait à l'ancien transport SSH, supprimé en C3. |
| 12 Profil | Langue sélectionnable | Langue affichée mais verrouillée sur Français | Spécification : français uniquement. |
| 01 Accueil | Graphe à deux courbes (envoi, réception) | Une courbe « données échangées par heure » | Le journal ne distingue pas encore envoi et réception par heure de façon fiable ; une courbe unique, exacte, vaut mieux que deux courbes approximatives. |
| 04 Activité | Colonne « Par » = profil de l'auteur | Nom du profil **de cet ordinateur** pour toute ligne | Les événements de synchronisation n'enregistrent pas l'auteur côté distant. Étiquette à ne pas lire comme une preuve d'auteur (limite listée dans le rapport). |
| 02 Appareils | Débit et file d'attente par appareil | Absents | Le démon ne mesure pas encore ces valeurs par appareil. |
| 03 Fichiers | Lignes mêlant dossiers et fichiers | Dossiers d'abord, puis fichiers par nom | Tri prévisible pour un public non technique. |

## 2. Écarts de rendu mesurés (régression visuelle)

Méthode (`tests/e2e/visual_compare.py`, **fixée avant toute mesure**) : niveaux de gris, flou de 6 px, mise à l'échelle à 360 px de large,
écart absolu moyen sur 255 ; **seuil cible 4,0**. Données d'exemple tirées de `design/` (serveur de démonstration
`tests/e2e/demo_server.py`).

**Résultat : le seuil cible n'est atteint sur aucun des 14 écrans.** Les écarts mesurés sont consignés dans
`tests/e2e/visual_baseline.json` (mesure + 1,5 de marge) ; le test automatique empêche seulement une **dégradation** par rapport à ces
valeurs. Le seuil n'a **pas** été relevé pour faire passer les tests.

| Écran | Écart mesuré | Cause principale constatée |
|---|---|---|
| 04 Activité | 4,7 | Colonnes et filtres légèrement différents |
| 06 Sécurité | 5,4 | Bloc « Corbeille » sans colonne « Supprimé depuis » (le démon ne garde pas l'origine) |
| 02 Appareils | 8,3 | Pas de débit/file par carte ; barres de progression absentes |
| 05 Conflits | 9,0 | Comparaison par appareil sans extrait de contenu ; mise en page de la liste |
| 13 Paramètres | 9,2 | Sous-menu latéral en ancres, lignes sans barre de sauvegarde globale |
| 09–11 Assistant | 9,7 – 11,1 | Hauteur de la carte, position de la jauge du panneau vert |
| 03 Fichiers | 9,9 → 13,0 | Détail : pas de cartes « Présent sur » identiques ; lignes plus hautes. **Depuis la PR « boutons »** : Modifier / Renommer / Supprimer (détail) et Renommer / Supprimer ce dossier (en-tête) n'existent pas dans la maquette mais sont indispensables à un usage sans ligne de commande ; la valeur enregistrée passe à 13,1 (`visual_baseline.json`). Le seuil cible 4,0 n'est pas modifié. |
| 01 Accueil | 13,3 | Panneau « Activité » : une courbe, gabarit des cartes d'appareils |
| 12 Profil | 14,5 | Deux colonnes différentes (empreinte à droite) |
| 08 Suppression | 14,6 | Fond flouté de la page Sécurité différent |
| 07 Appairage | 15,7 | Parcours différent (voir §1) |
| 14 États | 25,8 | Composants réorganisés ; hauteur de page différente |

Ces écarts sont **à reprendre avec un designer** : aucune comparaison pixel à pixel n'a été jugée utile au-delà.

## 3. Accessibilité

axe-core (WCAG 2.1 A/AA + bonnes pratiques) : **0 violation** sur les 14 écrans, dans l'état de démonstration. Non couvert : lecteur d'écran réel
(NVDA/Orca), contraste mesuré à la main hors axe, navigation clavier complète des fenêtres modales sur tous les navigateurs — **non vérifié**.
