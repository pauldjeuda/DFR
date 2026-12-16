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
* Appairage et découverte : voir la section « Découverte et appairage (C4) » ci-dessous. `dfr-ctl identity` et
  `dfr-ctl trust ID_PAIR fichier.crt` restent disponibles pour un appairage manuel d'administrateur.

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

## Découverte et appairage (C4)

**Découverte** : annonces UDP multicast (`239.255.77.20:7422`, TTL IP = 1, jamais routées) toutes les 30 s, contenant
uniquement l'identifiant du nœud, ses ports et « appairage en cours ». Aucun nom de fichier ni chemin. Une annonce
n'autorise rien ; entrées oubliées après 120 s, table bornée à 64. Si le multicast est bloqué, l'appairage fonctionne
quand même en saisissant l'adresse de l'autre machine.

**Appairage par code** (`dfr-ctl pair-start` sur la machine A, `dfr-ctl pair-join HÔTE CODE` sur la machine B) :
* A affiche un code de 6 chiffres (généré par `secrets`), valable **5 minutes**, **5 essais**, **usage unique**, et écoute
  sur `[tls] pair_port` (7421) uniquement pendant ce temps.
* L'échange est un **SPAKE2** sur P-256 (`dfr/net/spake2.py`) : le code n'est jamais transmis et un écouteur ou un
  intermédiaire ne peut pas le retrouver par calcul hors ligne (au plus un code testé par essai en ligne). Ensuite chaque
  machine prouve qu'elle connaît la clé, **liée à l'empreinte de son certificat**, puis les certificats sont échangés et
  enregistrés (`<id>.crt` + `<id>.json` pour l'adresse). Aucun secret n'est écrit sur disque.
* Un pair déjà appairé, une table pleine (4 pairs) ou un identifiant invalide sont refusés. Le code n'est jamais journalisé.
* Les pairs appairés s'ajoutent à ceux de `[peers]` (section désormais facultative) au rechargement de la configuration,
  déclenché automatiquement.

**Révocation** : `dfr-ctl revoke ID_PAIR` supprime son certificat ; les liaisons ouvertes sont coupées à la requête
suivante. Pour ré-appairer la même machine, révoquer des deux côtés puis recommencer.

**Pare-feu** (`dfr-ctl firewall [HÔTE]`) : diagnostic **en lecture seule** (ufw/firewalld actifs ? port joignable :
ouvert / fermé / filtré / injoignable ?) ; la commande d'ouverture des ports 7420 et 7421 est *proposée*, jamais exécutée.
