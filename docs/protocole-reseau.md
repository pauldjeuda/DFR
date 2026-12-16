# Protocole réseau DFR (version 1)

## Liaison et identité

* TCP, port **7420** par défaut (`[tls] port`). **TLS 1.3 uniquement**, certificat serveur **et** client obligatoires.
* Chaque nœud a une identité propre : paire de clés ECDSA P-256 et certificat auto-signé créés au premier démarrage
  (`/var/lib/dfr/tls/node.crt`, `node.key` en 0600). L'identité d'un nœud est l'**empreinte SHA-256 de son certificat**.
* Seuls sont acceptés les nœuds dont le certificat est dans `[tls] peers_dir` (un fichier `<id>.crt` par pair) **et** dont
  l'identifiant figure dans `[peers]`. Le client épingle le certificat du pair : si le pair présente une autre identité
  (machine réinstallée, usurpation), la connexion est refusée avec un message clair. Aucune autorité de certification, aucun nom DNS.
* Un client inconnu ne reçoit **aucune donnée et aucun message d'erreur applicatif** : la connexion est fermée à la poignée
  de main. Le refus est journalisé côté serveur (`peer_refused`, au plus une fois par minute et par adresse).
* Appairage : la gestion des certificats par code à 6 chiffres arrive au chantier C4. D'ici là,
  `dfr-ctl identity` affiche l'empreinte et `dfr-ctl trust ID_PAIR fichier.crt` enregistre le certificat d'un pair.

## Trames

`[4 octets longueur][JSON UTF-8]` puis un corps binaire de `body` octets (flux, jamais chargé en mémoire). En-tête ≤ 1 Mio.
Requête : `{"v":1,"op":…,"args":{…},"body":N}`. Réponse : `{"ok":true,"result":…,"body":N}` ou
`{"ok":false,"code":…,"error":"…"}`. Une version de protocole non gérée provoque `code: "version"` : le client affiche
« n'utilise pas la même version de DFR … Mettez à jour toutes les machines ensemble. »

## Opérations

| `op` | Rôle |
|---|---|
| `hello` | nom du nœud, version du protocole |
| `rpc` | opérations de l'index sur liste blanche : `list`, `stat`, `hash`, `record`, `apply-delete`, `mkdir`, `apply-rename`, `save-conflict`, `restore-conflict` |
| `get` | lecture d'un fichier à partir d'un `offset` (reprise) sur `length` octets (delta) ; en-tête : taille, SHA-256, mtime, mode |
| `blocks` | SHA-256 de chaque bloc de 1 Mio (delta, fichiers ≥ 16 Mio) |
| `put-status` | taille déjà reçue d'un envoi interrompu (reprise) |
| `put` | dépôt d'un fichier (complet, repris, ou delta : blocs modifiés seulement) |
| `put-batch` | jusqu'à 200 petits fichiers (≤ 4 Mio au total) en un aller-retour |

## Garanties du récepteur

1. Chemin validé par `safe_path` (pas de `..`, pas d'absolu, pas de sortie de la racine, **`.dfr/` jamais exposé**, liens
   symboliques sortants non suivis).
2. Écriture dans `.dfr/tmp/.recv-*.part` (reprise possible), **SHA-256 recalculé** à l'arrivée : en cas d'écart, le
   partiel est supprimé, l'émetteur est informé (`corrupt`) et retransmet (3 essais).
3. **Écriture conditionnelle** : si le fichier local a été modifié et que le démon ne l'a pas encore enregistré
   (`sha256` disque ≠ index), le dépôt est refusé (`busy`) et rejoué plus tard. Cela ferme la limite signalée en C2
   (écrasement d'une édition locale non vue). Une fenêtre de quelques millisecondes subsiste entre cette vérification et le
   `rename` atomique final.
4. Mise en place par `rename` atomique, puis enregistrement dans l'index avec le vecteur de versions de l'émetteur.

## Mise à niveau

Le protocole est **incompatible** avec l'ancien transport SSH/rsync de la v0.1.0 (qui n'existe plus). Tous les nœuds doivent
être mis à jour **ensemble** ; un nœud resté en v0.1.0 ne peut simplement plus joindre les autres (pas de corruption : il
n'y a plus de canal commun). Le schéma de la base d'état (v3) est inchangé par C3 ; il se migre automatiquement.
