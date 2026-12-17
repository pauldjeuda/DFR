# Performances du transport (chantier C3)

Ces mesures viennent d'un **seul environnement de test** (conteneur Linux, 4 cœurs, disque virtuel, boucle locale
`127.0.0.1`). Elles servent à comparer l'ancien et le nouveau transport *dans les mêmes conditions*, pas à prédire les
débits d'un vrai réseau (latence et bande passante absentes). Reproductibles avec les deux scripts ci-dessous.
Le chantier C7 complétera avec des mesures sur 4 distributions et un vrai réseau.

| Script | Rôle |
|---|---|
| `python tests/perf/bench_transport.py --gib 1 --small 1000` | nouveau transport : deux nœuds réels (serveur TLS 1.3 + client), jeux de données aléatoires, vérification SHA-256 de chaque résultat |
| `tests/perf/bench_rsync_baseline.sh 1 1000` | référence : `rsync -a` sur SSH (mêmes options que la v0.1.0), avec un `sshd` jetable sur le port 2222 (clés temporaires) |

## Résultats (1 Gio et 1 000 petits fichiers de 2 à 10 Kio, aléatoires)

| Scénario | Ancien (rsync/SSH v0.1.0) | Nouveau (TLS 1.3 de DFR) |
|---|---|---|
| 1 000 petits fichiers (5,9 Mo) — durée | 0,36 s pour le seul rsync, **mais** l'ancien transport lançait en plus 3 appels SSH + Python par fichier (`begin-apply`, `hash`, `record`) : ≈ 0,055 s l'un, soit **≈ 164 s** estimés pour 1 000 fichiers (mesuré sur 20 appels, extrapolé ; borne basse car sans le démarrage complet de `dfr-ctl`) | **1,10 s** (lots de 200 fichiers, vérification et enregistrement inclus) |
| 1 000 petits fichiers — octets émis | 5 976 705 | 6 097 698 |
| 1 fichier de 1 Gio, premier envoi — durée | 2,00 s | 1,94 s |
| 1 fichier de 1 Gio, premier envoi — octets | 1 074 004 067 | 1 073 742 278 |
| 1 Gio, 1 Mio modifié (envoi) — durée | 2,28 s | **3,96 s** |
| 1 Gio, 1 Mio modifié (envoi) — octets | 1 179 883 | **1 048 997** |
| 1 Gio, 1 Mio modifié (réception par le client) — durée / octets | non applicable (l'ancien code téléchargeait par rsync entier) | 4,28 s / 1 048 576 |

## Lecture honnête

* **F3 (IT-07) tenu** : 1 Gio avec 1 Mio modifié → **≈ 1 Mio** transféré (seuil : < 20 Mio), dans les deux sens.
* Le delta de DFR est **plus lent que celui de rsync** sur cette machine (≈ +70 % ici) : il relit et hache le fichier
  entier côté émetteur *et* récepteur, puis recopie localement la base avant d'appliquer les blocs. C'est le prix des
  blocs fixes de 1 Mio sans dépendance externe. Sur un vrai lien de quelques dizaines de Mbit/s, les secondes gagnées sur
  les octets (1 Gio contre 1 Mio) dominent largement ce surcoût de CPU/disque.
* **Limite assumée** : blocs fixes de 1 Mio, sans fenêtre glissante comme rsync. Une modification *en place* ne
  transfère que les blocs touchés ; une **insertion** ou une **suppression au milieu** d'un gros fichier décale tous les
  blocs suivants et retransfère donc tout le reste du fichier (ici, un cas sans importance pour des documents
  courants, mais gênant pour des images disque ou des bases de données). Le delta ne s'applique qu'aux fichiers ≥ 16 Mio.
* Le comparatif « 1 000 petits fichiers » est une **estimation** pour la partie appels SSH ; elle n'a pas été mesurée sur
  l'ancien code lui-même (l'ancien chemin de code est supprimé dans cette branche).
* `max_parallel_transfers = 4` par défaut. Pas de réglage fin du parallélisme ni de mesure sur disque rotatif.

## Ce qui n'est pas mesuré (non vérifié)

Mémoire et CPU du démon au repos et en charge, latence de détection, comportement sur 5 nœuds, réseau avec perte ou
latence, Debian 12/13 et Ubuntu 22.04/24.04 (seule l'image de ce conteneur a servi). Voir C7.

---

# Mesures du chantier C7 (2026-12-16)

**Environnement** : conteneur Ubuntu 24.04, 4 cœurs, Python 3.13, 3 démons `dfr` réels (processus séparés, TLS 1.3, appairés
par code), boucle locale `127.0.0.1`, disque virtuel. **Une seule distribution, un seul passage par mesure** : pas de
statistique, pas de réseau réel, pas de disque rotatif. Méthode reproductible :

```bash
DFR_QUALIF=1 python3 -m pytest tests/qualification -v -s -k "01b or 01c or 01d"   # 01c dure ≈ 16 min
```

Seuils : ceux de `docs/exigences-trace.md`, **inchangés**.

| Mesure | Seuil | Résultat | Verdict |
|---|---|---|---|
| Latence de réplication d'un petit fichier (100 o, 10 essais) | < 5 s de bout en bout, détection < 2 s | médiane 0,25 s, max 0,28 s | **Tenu** |
| Rafale de 1 000 petits fichiers (200 o) sur 2 pairs | critère d'essai : < 60 s | 6,6 s | **Tenu** |
| 10 000 fichiers (200 o) convergés sur 3 nœuds, files vides | critère d'essai : < 900 s | 625 s (réconciliation 300 s) ; 441 s avec réconciliation 60 s | **Tenu** (lent : voir ci-dessous) |
| Mémoire résidente par démon à 10 000 fichiers | < 50 Mo (cible « à confirmer ») | 72 / 70 / 78 Mio | **NON tenu** |
| CPU moyen au repos à 10 000 fichiers (fenêtre de 310 s) | < 2 % d'un cœur (cible « à confirmer ») | 14,7 / 14,1 / 14,5 % | **NON tenu** |
| — après optimisation (chantier perf, PR #11), mêmes conditions : convergence 10 000 fichiers | critère d'essai : < 900 s | 94 s | **Tenu** |
| — après optimisation : mémoire résidente (RSS) à 10 000 fichiers | < 50 Mo | 64 / 53 / 56 Mio | **NON tenu** en RSS ; voir mémoire privée ci-dessous |
| — après optimisation (avant correctif des liaisons mortes) : CPU au repos (310 s) | < 2 % d'un cœur | 3,1 / 6,3 / 7,4 % | **NON tenu** |
| — final (PR #11) : mémoire **privée** à 10 000 fichiers | < 50 Mo (mesure précisée par le propriétaire) | 48 / 34 / 33 Mio (autres essais : 42/30/33 ; 53/45/39) | **Tenu, marge faible et variable** |
| — final (PR #11) : CPU au repos (310 s) | < 2 % d'un cœur | 0,4 / 0,5 / 0,5 % (win : 0,45–0,48 %) | **Tenu** |
| Débit gros fichier, connexions | voir C3 ci-dessus (1 Gio en 1,9 s en local) ; **nombre de connexions non mesuré** | — | **Non vérifié** |

## Chantier d'optimisation (PR #11) — mesuré, seuils inchangés

Cause trouvée par profilage (cProfile, 3 000 fichiers, une réconciliation : 7,5 s de CPU) : chaque passage envoyait **un `stat`
par fichier et par pair** et ré-enregistrait (commit) chaque fichier. Correctifs : (1) l'inventaire déjà reçu du pair sert de
réponse (0 `stat` par fichier) ; (2) plus de commit quand rien ne change ; (3) opération `digest` : si l'empreinte d'arbre du pair
égale la nôtre, l'inventaire n'est pas demandé ; un passage complet est refait tous les 12 passages (≈ 1 h) ; (4) les fichiers
inchangés (taille, mtime, inode) et identiques chez tous les pairs ne repassent plus par `_sync_path`.
Résultat sur 3 démons réels, 10 000 fichiers (`test_01c`, un seul essai par état — dispersion non mesurée) :
convergence 625 → 94 s ; RSS 72/70/78 → 64/53/56 Mio ; CPU « au repos » 14,7/14,1/14,5 → 3,1/6,3/7,4 %.
**Les deux seuils (mémoire < 50 Mo, CPU < 2 %) restent non tenus**, `test_01c` échoue donc toujours, volontairement.
Diagnostic complémentaire (journal `reconcile_pass`, ajouté : durée, CPU et pairs « rapides » de chaque passage) :
* un passage **rapide avec tous les pairs coûte 0,3 à 0,6 s de CPU** à 10 000 fichiers (état stable) ; avec une
  réconciliation toutes les 60 s, le CPU moyen mesuré sur 120 s est ≈ 1 % sur les 3 nœuds (un essai) ;
* la fenêtre de 310 s de `test_01c`, qui démarre ≈ 2 min après la convergence, contient encore **un passage non rapide**
  (7 à 21 s de CPU : les empreintes d'arbre diffèrent encore transitoirement entre nœuds, cause non élucidée) ; c'est lui
  qui fait dépasser 2 % (2,6 / 5,2 / 6,4 % sur un second essai). Sur 3 000 fichiers, les trois bases sont identiques 60 s
  après la convergence ;
* **mémoire** : 41 Mio mesurés à 0 fichier (≈ 31 Mio d'imports : cryptography, Flask…) ; à 10 000 fichiers 53–75 Mio selon
  le moment (pic pendant les passages complets). Le seuil de 50 Mo ne laisse que ≈ 9 Mio pour l'inventaire : il n'est pas
  atteignable sans changer l'architecture (inventaire par pages) ou sans relever le seuil, *décision du propriétaire* — non modifié.

**Pagination de l'inventaire (demandée) : déjà en place** sur le fil (`list` par pages, `next`) depuis la correction de la trame
de 1 Mio ; elle borne la trame, pas le RSS. Mesure en processus (5 000 fichiers, `tracemalloc`) : un passage complet fait
monter le pic Python de ≈ 10 Mio, et `malloc_trim(0)` rend l'essentiel du RSS gagné : le surplus est donc **transitoire**
(allocateur), pas de la donnée vivante. J'ai essayé `gc.collect()` + `malloc_trim(0)` en fin de passage sur 3 démons réels :
RSS 66 / 59 / 68 Mio (contre 64 / 53 / 56 sans), CPU 2,4 / 2,6 / 3,0 % — **aucun gain mesurable** ; changement abandonné
(non livré). Le RSS relevé 93 s après le début vient surtout de la rafale d'indexation initiale (la première passe coûte
≈ 20 s de CPU et se fait pendant la rafale), pas d'un passage de réconciliation.

**Profil mémoire d'un vrai démon pendant la rafale de 10 000 fichiers** (`tracemalloc` temporaire, retiré ; `smaps` du processus) :
* la donnée Python vivante est **faible : 1,3 à 3 Mio** (pic ≤ 3 Mio) ; ni les files `pending`/`queued_pushes` ni l'inventaire
  ne sont en cause ;
* `MALLOC_ARENA_MAX=2` : sans effet (65 / 54 / 55 Mio contre 64 / 53 / 56) ;
* le RSS d'un démon **inclut ≈ 24 Mio de pages de bibliothèques partagées** (interpréteur Python, `cryptography`), communes
  à tous les processus Python du système. Mémoire privée (anonyme) mesurée à 10 000 fichiers : node-a 41 Mio, node-b 30 Mio ;
  PSS (part proportionnelle) : 48 et 36 Mio. node-a (qui indexe l'arbre d'origine) a un tas de ≈ 12 Mio, b ≈ 10 Mio.

Conclusion : au sens **RSS**, le seuil de 50 Mo n'est pas tenu (53–65 Mio) ; au sens **mémoire privée/PSS** il est tenu sur
b et c et frôlé sur a (PSS 48). Le texte du seuil (« < 50 Mo par démon ») ne dit pas quelle mesure : **ambiguïté d'exigence
à trancher par le propriétaire**. Le test garde le RSS (mesure la plus sévère) ; aucun seuil ni mesure modifié.

**Cause du passage non rapide : trouvée et corrigée.** Le journal `reconcile_pass` donne désormais la raison de chaque repli sur
l'inventaire complet. Les bases des 3 nœuds sont identiques (vérifié en lisant les `state.db` toutes les 15 s) ; le repli venait de
`digest failed: TransportError` (« Broken pipe ») : le pair avait fermé les liaisons restées au repos, et la reprise unique
de `Transport._with_conn` retombait sur une autre liaison morte du lot. Correctif : à la première liaison réutilisée morte, toutes
les liaisons au repos de ce pair sont fermées et une neuve est ouverte (test unitaire, qui échoue sans le correctif). Résultat : tous les passages de la fenêtre sont rapides (0,3–0,6 s)
et le CPU au repos tombe à 0,4–0,5 % (3 mesures, dont `test_01c` qui passe).
**Réserves** : la mémoire privée varie d'un essai à l'autre (33 à 53 Mio selon le nœud et le moment ; le nœud d'origine,
qui indexe l'arbre, est le plus gros) ; un essai sur quatre a dépassé 50 Mio. Les mesures sont peu nombreuses, sur un seul
environnement (Ubuntu 24.04, boucle locale).

## Lecture honnête et correctifs proposés (non implémentés dans C7)

* **CPU au repos : 14 %** — ce n'est pas du repos réel : toutes les 300 s chaque démon liste et compare l'inventaire complet
  des 10 000 fichiers avec chaque pair, soit ≈ 40 s de CPU par passage. À 1 000 fichiers le coût est proportionnellement
  dix fois moindre. *Correctif proposé* : échanger d'abord une empreinte d'arbre (hachage par dossier) et ne lister que
  les dossiers différents ; ne pas relire ni re-comparer ce qui n'a pas changé depuis la dernière réconciliation réussie.
  Le seuil est conservé tel quel ; il faut un chantier dédié (hors périmètre C7, qui qualifie).
* **Mémoire : ≈ 75 Mio** — la part de l'interpréteur et celle de l'inventaire en mémoire n'ont **pas** été séparées (non mesuré) ;
  une mesure à 0 fichier est à faire pour trancher. Le seuil de 50 Mo était marqué « à confirmer » : *à décider par le propriétaire*
  (relever le seuil à ≈ 100 Mio, ou travailler l'inventaire par pages côté démon). Non modifié ici.
* **Convergence de 10 000 fichiers** : des pairs b↔c se retirent mutuellement des fichiers déjà reçus de a
  (`bootstrap_receive` / `sync_pull` redondants observés dans les journaux). Cela gonfle le temps et le CPU ; à étudier.
* Deux défauts réels trouvés pendant ces mesures ont été **corrigés** (voir `docs/qualification.md`) : la demande d'appairage
  immédiatement après une autre, et l'inventaire dépassant la limite de trame de 1 Mio vers 7 000–10 000 fichiers.
