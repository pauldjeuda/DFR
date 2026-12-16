# Décisions d'architecture

La version 1 du dossier de référence autorise un démon Python si l'équipe acte ce choix en phase 0. DFR retient Python 3.10 (minimum) pour le démon afin d'implémenter et maintenir les règles de réplication, conflits, tombstones et contrôle local dans un code commun. Le noyau Linux, `rsync`, SSH, SQLite et systemd restent les mécanismes du système.

| Sujet | Décision |
|---|---|
| Démon | Python 3.10+, surveillance inotify via libc, sans dépendance Python pour inotify |
| Configuration | INI (`/etc/dfr/dfr.conf`) |
| Transfert | rsync sur SSH ; aucune socket TCP propriétaire |
| Index | SQLite en mode WAL |
| Contrôle local | Socket Unix, JSON par ligne |
| Conflit | mtime le plus récent ; égalité départagée par ordre lexicographique des identifiants ; version perdante archivée |
| Suppression | Tombstone synchronisé et mise en corbeille, rétention par défaut de 7 jours |
| Interface | Flask local sur loopback ; exposition réseau uniquement derrière HTTPS et authentification |

La sélection Python remplace le premier squelette C99, qui n'avait pas encore de moteur fonctionnel. Elle suit l'alternative explicitement admise au §3.6 du dossier de référence.

## Décisions du chantier C2 (cohérence indépendante des horloges)

| Sujet | Décision |
|---|---|
| Ordre des versions | **Vecteurs de versions** `{node_id: compteur}` par fichier et par tombstone (colonnes `files.vv`, `tombstones.vv`, schéma v3). Un nœud n'incrémente que son propre compteur, lors d'une modification locale constatée (empreinte différente de celle enregistrée). Aucune horloge n'intervient dans la décision « qui est plus récent ». |
| Conflit | Vecteurs concurrents (ni l'un ni l'autre ne domine, ou vecteurs égaux avec contenus différents) → conflit. Gagnant déterministe : mtime le plus récent, puis plus petit identifiant. **La version perdante est toujours conservée** (`.dfr/conflicts`). Le résultat reçoit `bump(merge(L, R))` : il domine les deux, donc aucun faux conflit ensuite. |
| Suppression | Le tombstone porte `bump(vecteur du fichier)`. Il l'emporte si son vecteur couvre celui du fichier ; sinon (modification concurrente ou postérieure) **la modification est conservée**. |
| mtime | Départage uniquement des versions *réellement concurrentes* et repli pour un pair sans vecteur (ancienne version). L'écart d'horloge reste signalé (informatif). |
| `stat.dirty` | Un pair dont le disque diffère de son index (modification locale pas encore enregistrée) répond `dirty` : l'appelant ne décide rien. Évite d'écraser une modification non encore vue (voir limite ci-dessous). |
| Migration | Les états existants reçoivent `{"_init":1}` partout : contenus identiques = versions égales, contenus différents = concurrents. |
| Horloge injectable | `dfr/clock.py` (`now()`, `now_ns()`, `set_source()`), utilisée par l'état, les garde-fous et la purge. |

**Limite connue (traitée au chantier C3)** : avec le transport rsync actuel, un pair peut écraser un fichier que
l'utilisateur vient de modifier sur l'autre machine *avant* que son démon ne l'ait vu (fenêtre de quelques centaines de
millisecondes, debounce). Le nouveau protocole TLS devra écrire « seulement si l'empreinte locale est celle de l'index ».
