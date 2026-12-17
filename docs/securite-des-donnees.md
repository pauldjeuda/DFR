# Sécurité des données

> La réplication **n'est pas une sauvegarde** : une suppression ou une corruption se propage. DFR ajoute donc des
> garde-fous qui arrêtent les pertes de masse *avant* qu'elles ne se propagent. Faites aussi une sauvegarde
> indépendante de vos fichiers importants.

Ce document décrit chaque garde-fou du chantier C1, ses seuils, comment les régler et ce qui est testé.
Section `[safety]` de `/etc/dfr/dfr.conf` :

```ini
[safety]
max_delete_count = 100     ; au-delà : suppressions suspendues
max_delete_percent = 30    ; au-delà (de l'arborescence connue) : suspendues
percent_min_files = 10     ; la règle des pourcentages ne s'applique qu'à partir de ce nombre de fichiers
require_mount = false      ; true : le dossier partagé doit être un point de montage
peer_stale_days = 30       ; un pair absent plus longtemps revient « à revoir »
```

## 1. L'opération `list` ne modifie plus rien

Avant, demander la liste des fichiers d'un pair écrivait dans sa base (création de tombstones « maintenant » pour tout
fichier connu mais absent du disque). Une racine démontée ou vide pouvait donc se transformer en suppression générale.
Désormais `list` (et `stat`, `hash`) sont en **lecture seule** ; seule la réconciliation du démon local détecte les
fichiers disparus, et elle passe par les garde-fous ci-dessous.
*Test :* `test_remote_list_never_writes_state` (compare toutes les tables avant/après).

## 2. Dossier partagé introuvable, vide ou remplacé : état `root_unavailable`

DFR écrit `.dfr/root-id` (un identifiant) dans le dossier partagé à la première utilisation et mémorise le même
identifiant dans sa base. À chaque seconde, le démon vérifie :

| Cas | Raison affichée | Message |
|---|---|---|
| dossier absent | `root_missing` | « Le dossier partagé est introuvable. Rien n'a été supprimé sur vos autres appareils. » |
| `require_mount = true` et pas de montage | `not_mounted` | « Le disque du dossier partagé n'est pas branché… » |
| identifiant absent (autre disque, dossier recréé) | `sentinel_missing` | « …semble avoir été remplacé ou vidé… » |
| identifiant différent | `sentinel_mismatch` | « …n'est plus celui que DFR connaît… » |
| dossier vide alors que DFR y connaissait des fichiers | `root_empty` | « …est vide alors que DFR y connaissait des fichiers… » |

Dans cet état : **aucune suppression, locale ou propagée**, aucune réplication ni réception ; les autres appareils
reçoivent un refus pour toute opération (`list`, `stat`, `apply-delete`…) : une racine suspecte ne répond plus.
`dfr-ctl status` indique `"state": "root_unavailable"` et la raison. Le retour du disque est détecté tout seul
(la surveillance du dossier est alors recréée et une réconciliation est lancée).

Si le dossier a *vraiment* été remplacé ou vidé volontairement : `sudo dfr-ctl confirm-root` (ou le bouton de
l'interface). Les fichiers connus mais absents passent alors par le garde-fou de suppression massive (§3).

Mise à niveau depuis la v0.1.0 : la base n'a pas d'identifiant de racine ; si le dossier contient des fichiers il est
adopté, s'il est vide alors que la base connaît des fichiers il est refusé (`root_empty`).
Le démon ne recrée plus le dossier partagé s'il connaît déjà des fichiers.
*Tests :* `test_unmounted_root_blocks_everything_and_propagates_nothing`, `…root_emptied_by_mistake…`,
`…remote_operations_refuse…`, `…recovery_when_the_disk_comes_back`, `…confirm_root…`, `…require_mount…`,
`test_upgrade_from_v010…`, et un démon réel en sous-processus (`test_daemon_process.py`).

## 3. Suppression massive : suspension et confirmation

Les suppressions sont **suspendues** (lot « en attente de confirmation ») si, dans une fenêtre de 2 minutes pour une
même origine (ce poste, ou un pair donné) :

* leur nombre dépasse `max_delete_count`, **ou**
* elles dépassent `max_delete_percent` % de l'arborescence connue (à partir de `percent_min_files` fichiers, pour ne pas
  bloquer la suppression de 1 fichier sur 3).

Les créations et modifications continuent. Pendant l'attente, les fichiers concernés ne sont pas renvoyés en douce
par les pairs et leurs pairs ne les redonnent pas. Cela vaut pour les trois chemins de suppression : événements locaux,
réconciliation, et suppressions demandées par un pair (lot de la réconciliation ou opération poussée `apply-delete`).

```sh
sudo dfr-ctl safety                 # lots en attente, seuils, éléments « à revoir »
sudo dfr-ctl confirm-deletes [ID]   # applique les suppressions (aussi chez les pairs, sans seconde confirmation)
sudo dfr-ctl cancel-deletes [ID]    # « Annuler et restaurer »
```

*Annuler* d'une suppression **locale** restaure les fichiers depuis les versions conservées (`.dfr/versions`), sinon
depuis un pair qui les a encore ; ce qui ne peut pas être restauré est compté (`unrecoverable`). *Annuler* d'une
suppression demandée par un **pair** garde les fichiers ici et les « réaffirme » (modification récente) : ils
reviennent chez le pair. Limite connue : pour des suppressions poussées une par une par un pair, les premières
(jusqu'au seuil) sont appliquées avant la suspension ; le lot de réconciliation, lui, est évalué en entier.
*Tests :* 500 fichiers suspendus puis confirmés ; 150 annulés et restaurés ; seuil en pourcentage ; petites
suppressions non bloquées ; suppressions massives de pairs confirmées/annulées ; rafale `apply-delete` coupée au seuil.

## 4. Tombstones : purge par acquittement, pairs absents

Un tombstone (trace d'une suppression) n'est purgé que lorsque **tous** les pairs actifs l'ont acquitté **et** que la
rétention (`trash_retention_days`, 7 j) est écoulée. Un pair absent de 8 jours reçoit donc toujours la suppression à son
retour : aucune résurrection.

Un pair non joint depuis plus de `peer_stale_days` (30 j) est **périmé** : il ne bloque plus la purge, mais à son retour
ses fichiers inconnus du cluster ne sont **pas** propagés : ils sont copiés dans `.dfr/conflicts/<date>-<pair>-a-revoir/`
et listés « à revoir » (`dfr-ctl safety`). La protection joue dans les deux sens : le pair qui revient n'envoie pas non
plus ses fichiers inconnus. Pour chaque élément : `dfr-ctl restore ID` le garde (il se propage alors), 
`dfr-ctl dismiss-review ID` l'écarte (il est supprimé partout, avec corbeille).
*Tests :* pair absent 8 jours (horloge injectée) ; pair absent 40 jours (fichiers « à revoir », aucune résurrection,
restauration et rejet).

## 5. Intégrité : SHA-256 complet, toujours

Le repli `meta:taille:mtime` pour les gros fichiers est supprimé : tout fichier est empreinté en SHA-256, lu **par
blocs de 1 Mio** (mémoire constante, vérifiée par `tracemalloc` sur 128 Mio). Un cache `(taille, mtime_ns, inode)`
évite de relire un fichier inchangé. À l'arrivée, chaque fichier téléchargé est vérifié **avant** d'être placé dans le
dossier partagé ; un écart déclenche un nouveau téléchargement. `max_hash_size_mb` est conservé pour compatibilité
mais n'a plus d'effet. Coût : hacher 300 Mio prend de l'ordre d'une seconde sur un disque courant (mesures de
débit : `docs/performance.md`, chantier C7).

## 6. Répertoires vides

Les répertoires (y compris vides) sont répliqués à la création et à la suppression, avec leurs tombstones. Un
répertoire n'est supprimé chez un pair que s'il est **vide** : ses fichiers ont leurs propres suppressions.

## 7. Disque plein (ajouté en C7)

Quand le disque d'un appareil est plein, le fichier reçu est écrit dans `.dfr/tmp` (jamais visible dans le dossier partagé) ; si
l'espace manque, le récepteur répond « espace disque insuffisant sur ce poste » et l'émetteur réessaie plus tard. Aucun fichier
tronqué n'apparaît. Test : `tests/qualification` scénario 3 et `test_full_disk_on_receiver_answers_clearly_*`. **Non fait** :
afficher cet état dans l'interface.

## Risques résiduels

* Les garde-fous empêchent les pertes **de masse** ; une suppression volontaire d'un seul fichier se propage (avec
  corbeille, 7 jours).
* Un utilisateur qui confirme une suppression massive en connaissance de cause la propage ; la corbeille reste le filet.
* `unrecoverable` > 0 après une annulation : le fichier n'avait pas encore de version conservée ni de copie chez un pair.
* Le dernier état connu d'un pair absent ne peut pas être « réparé » sans confirmation humaine : c'est voulu.
