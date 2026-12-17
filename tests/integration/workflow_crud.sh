#!/usr/bin/env bash
# Workflow complet : (1) génération du .deb depuis les sources versionnées, contrôle et installation dans un conteneur vierge ;
# (2) deux machines appairées par code ; (3) CRUD du dossier partagé depuis l'application (navigateur réel) avec contrôle de
# la réplication sur la 2e machine à chaque étape ; (4) cas négatifs ; (5) arbres identiques, aucune file en attente.
# Usage : workflow_crud.sh SORTIE_DIR     Prérequis : dockerd lancé, NODE_PATH avec playwright, image de base Ubuntu 24.04.
# Variante réseau avec proxy HTTPS : voir Dockerfile.proxy (fichiers ca-bundle.crt dans le contexte).
set -u
out=${1:?dossier de sortie}; mkdir -p "$out"; out=$(cd "$out" && pwd)
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../.." && pwd)
fail=0; total=0
ok() { total=$((total+1)); echo "OK    $*"; }
ko() { total=$((total+1)); echo "ECHEC $*"; fail=$((fail+1)); }
step() { if eval "$2" >"$out/last.txt" 2>&1; then ok "$1"; else ko "$1 — $(tail -2 "$out/last.txt" | tr '\n' ' ' | cut -c1-200)"; fi; }
nodejs() { local c=$1; shift; nsenter -t "$(docker inspect -f '{{.State.Pid}}' "dfr-w$c")" -n node "$here/workflow.mjs" "$out" "$@"; }
sh_in() { local c=$1; shift; docker exec "dfr-w$c" bash -c "$*"; }
wait_for() { # wait_for SECONDES COMMANDE  -> affiche le délai
  local t0; t0=$(date +%s); for _ in $(seq 1 "$1"); do if eval "$2" >/dev/null 2>&1; then echo $(( $(date +%s) - t0 )); return 0; fi; sleep 1; done; return 1; }

echo "== 1. Génération et installation du .deb =="
src=$(mktemp -d); (cd "$repo" && git archive HEAD | tar -x -C "$src")
step "le .deb se construit depuis les sources versionnées (git archive, sans dossier de travail)" "cd $src && bash scripts/build-deb.sh"
deb=$(ls "$src"/build/dfr_*_all.deb | tail -1)
step "le paquet est bien formé (dpkg-deb -I) : $(basename "$deb")" "dpkg-deb -I $deb"
step "le paquet contient démon, interface, unités systemd, pages de manuel, licence" \
  "dpkg-deb -c $deb | grep -q 'usr/sbin/dfrd' && dpkg-deb -c $deb | grep -q 'usr/bin/dfr-web' && dpkg-deb -c $deb | grep -q 'dfr.service' && dpkg-deb -c $deb | grep -q 'dfr-web.service' && dpkg-deb -c $deb | grep -q 'usr/share/man/man1/dfr-ctl' && dpkg-deb -c $deb | grep -q 'copyright' && dpkg-deb -c $deb | grep -q 'dfr.desktop'"
if command -v lintian >/dev/null; then step "lintian : aucune erreur ni avertissement" "! lintian --fail-on error,warning $deb | grep -E '^[EW]:'"; fi
ctx=$(mktemp -d); cp "$deb" "$ctx/dfr.deb"; cp -r "$repo/tests" "$ctx/tests"; cp /root/.ccr/ca-bundle.crt "$ctx/" 2>/dev/null || true
step "image vierge Ubuntu 24.04 : installation du .deb sans question (apt)" "docker build -q --network host -f $here/Dockerfile.proxy --build-arg BASE=ubuntu:24.04 --build-arg HTTPS_PROXY_URL=${HTTPS_PROXY:-http://127.0.0.1:45917} -t dfr-w-base $ctx"
step "image avec systemd" "docker build -q --network host -f $here/Dockerfile.systemd --build-arg FROM_IMAGE=dfr-w-base -t dfr-w-sd $ctx"

echo "== 2. Deux machines et appairage =="
docker network create dfrnet >/dev/null 2>&1 || true
for n in A B; do
  docker rm -f "dfr-w$n" >/dev/null 2>&1
  docker run -d --name "dfr-w$n" --hostname "ordi-$n" --network dfrnet --privileged --cgroupns=host \
    -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock dfr-w-sd >/dev/null
done
sleep 10
for n in A B; do sh_in $n "sed -i 's/^id = .*/id = ordi-${n,,}/' /etc/dfr/dfr.conf; systemctl restart dfr dfr-web"; done
sleep 6
step "dfr et dfr-web actifs sur A et B" "for n in A B; do docker exec dfr-w\$n systemctl is-active dfr dfr-web | grep -vq inactive || exit 1; done"
ip_a=$(docker inspect -f '{{(index .NetworkSettings.Networks "dfrnet").IPAddress}}' dfr-wA)
nodejs A welcome Alice >/dev/null; nodejs B welcome Bob >/dev/null
cp "$here/journey.mjs" "$out/journey.mjs"
res=$(nsenter -t "$(docker inspect -f '{{.State.Pid}}' dfr-wA)" -n node "$here/journey.mjs" show "$out"); code=$(echo "$res" | sed -n 's/^CODE=//p')
res2=$(nsenter -t "$(docker inspect -f '{{.State.Pid}}' dfr-wB)" -n node "$here/journey.mjs" join "$out" "$ip_a" "$code")
echo "$res2" | grep -q "JOIN=ok" && ok "appairage par code depuis l'interface (code $code)" || ko "appairage : $res2"
sleep 3

echo "== 3. CRUD depuis l'application (A) avec contrôle de la réplication sur B =="
# C — créer un dossier (bouton « Nouveau dossier »), un sous-dossier, importer des fichiers (bouton « Importer »)
step "C : dossier « Projets » créé dans l'interface" "nodejs A mkdir '' Projets | grep -q '^OK'"
d=$(wait_for 30 "docker exec dfr-wB test -d /srv/dfr/data/Projets") && ok "C : le dossier arrive sur B en ${d} s" || ko "C : dossier absent de B"
step "C : sous-dossier « 2026 »" "nodejs A mkdir Projets 2026 | grep -q '^OK'"
printf 'Rapport annuel\nligne 2 — accents éàü\n' > "$out/rapport.txt"
head -c 20971520 /dev/urandom > "$out/gros.bin"; big=$(sha256sum "$out/gros.bin" | cut -d' ' -f1)
step "C : import d'un fichier texte dans Projets/2026" "nodejs A upload Projets/2026 $out/rapport.txt | grep -q '^OK'"
d=$(wait_for 30 "[ \"\$(docker exec dfr-wB cat /srv/dfr/data/Projets/2026/rapport.txt)\" = \"\$(cat $out/rapport.txt)\" ]") && ok "C : le fichier arrive sur B en ${d} s, contenu identique" || ko "C : fichier absent ou différent sur B"
step "C : import d'un fichier binaire de 20 Mio" "nodejs A upload Projets $out/gros.bin | grep -q '^OK'"
d=$(wait_for 90 "[ \"\$(docker exec dfr-wB sha256sum /srv/dfr/data/Projets/gros.bin | cut -d' ' -f1)\" = $big ]") && ok "C : 20 Mio arrivent sur B en ${d} s, SHA-256 identique" || ko "C : gros fichier absent ou corrompu sur B"
# R — lire : liste, téléchargement, depuis A puis depuis B (la copie répliquée)
step "R : la liste de A affiche Projets/2026 avec rapport.txt" "nodejs A list Projets/2026 | grep -q 'rapport.txt'"
step "R : liste de B (interface de B) identique" "nodejs B welcome Bob >/dev/null; nodejs B list Projets/2026 | grep -q 'rapport.txt'"
res=$(nodejs A download Projets/2026/rapport.txt | sed -n 's/^DOWNLOADED=//p')
[ -n "$res" ] && cmp -s "$res" "$out/rapport.txt" && ok "R : téléchargement depuis A identique à l'original" || ko "R : téléchargement depuis A"
res=$(nodejs B download Projets/2026/rapport.txt | sed -n 's/^DOWNLOADED=//p')
[ -n "$res" ] && cmp -s "$res" "$out/rapport.txt" && ok "R : téléchargement depuis B (copie répliquée) identique" || ko "R : téléchargement depuis B"
step "R : lecture du contenu texte via l'API" "nodejs A api GET '/api/files/content?path=Projets/2026/rapport.txt' | grep -q 'Rapport annuel'"
# U — modifier (API de l'application : l'interface n'a pas de bouton) ; versions conservées visibles dans l'interface
step "U : contenu modifié (PUT /api/files/content)" "nodejs A api PUT /api/files/content '{\"path\":\"Projets/2026/rapport.txt\",\"content\":\"Version 2 corrigée\\n\"}' | grep -q '^API 200'"
d=$(wait_for 30 "[ \"\$(docker exec dfr-wB cat /srv/dfr/data/Projets/2026/rapport.txt)\" = 'Version 2 corrigée' ]") && ok "U : la modification arrive sur B en ${d} s" || ko "U : modification absente de B"
sleep 2
v=$(nodejs A versions Projets/2026/rapport.txt | sed -n 's/^VERSIONS=//p'); echo "$v" | grep -q "version conservée\|versions conservées" && ! echo "$v" | grep -q "^.*0 version" && ok "U : l'interface affiche la version précédente conservée" || ko "U : version précédente non affichée ($v)"
step "U : « Restaurer » (clic dans l'interface) remet la version 1" "nodejs A restore Projets/2026/rapport.txt | grep -q '^OK'"
d=$(wait_for 30 "[ \"\$(docker exec dfr-wB cat /srv/dfr/data/Projets/2026/rapport.txt)\" = \"\$(cat $out/rapport.txt)\" ]") && ok "U : la version restaurée arrive sur B en ${d} s" || ko "U : restauration non répliquée"
step "U : renommage (POST /api/files/rename)" "nodejs A api POST /api/files/rename '{\"path\":\"Projets/2026/rapport.txt\",\"destination\":\"Projets/2026/rapport-final.txt\"}' | grep -q '^API 200'"
d=$(wait_for 30 "docker exec dfr-wB test -f /srv/dfr/data/Projets/2026/rapport-final.txt && ! docker exec dfr-wB test -e /srv/dfr/data/Projets/2026/rapport.txt") && ok "U : le renommage arrive sur B en ${d} s" || ko "U : renommage non répliqué"
echo "fichier à la racine" > "$out/racine.txt"; nodejs A upload '' "$out/racine.txt" >/dev/null  # la racine ne doit pas devenir vide (protection C1)
wait_for 30 "docker exec dfr-wB test -f /srv/dfr/data/racine.txt" >/dev/null
# D — supprimer (API : l'interface n'a pas de bouton) ; la corbeille conserve
step "D : suppression du fichier (DELETE /api/files)" "nodejs A api DELETE '/api/files?path=Projets/gros.bin' | grep -q '^API 200'"
d=$(wait_for 30 "! docker exec dfr-wB test -e /srv/dfr/data/Projets/gros.bin") && ok "D : la suppression arrive sur B en ${d} s" || ko "D : suppression non répliquée"
step "D : le fichier supprimé est récupérable dans la corbeille de B" "docker exec dfr-wB bash -c 'find /srv /var/lib/dfr -path \"*trash*\" -name \"*gros.bin*\" | grep -q .'"
step "D : suppression d'un dossier entier" "nodejs A api DELETE '/api/files?path=Projets' | grep -q '^API 200'"
d=$(wait_for 40 "! docker exec dfr-wB test -e /srv/dfr/data/Projets") && ok "D : le dossier supprimé disparaît de B en ${d} s" || ko "D : dossier non supprimé sur B"

echo "== 4. Cas négatifs =="
step "N : sortie de la racine refusée (../../etc/passwd → 400)" "nodejs A api GET '/api/files/content?path=../../etc/passwd' | grep -q '^API 400'"
step "N : chemin interne .dfr refusé" "nodejs A api GET '/api/files?path=.dfr' | grep -Eq '^API (400|404)'"
nodejs A mkdir '' Doublon >/dev/null
step "N : un dossier du même nom est refusé (409)" "nodejs A api POST /api/files/directories '{\"parent\":\"\",\"name\":\"Doublon\"}' | grep -q '^API 409'"
step "N : nom de dossier invalide (../x) refusé" "nodejs A api POST /api/files/directories '{\"parent\":\"\",\"name\":\"../x\"}' | grep -q '^API 400'"
step "N : requête sans jeton CSRF refusée" "docker exec dfr-wA python3 -c \"import urllib.request,sys
r=urllib.request.Request('http://127.0.0.1:8080/api/files/directories',data=b'{\\\"parent\\\":\\\"\\\",\\\"name\\\":\\\"Pirate\\\"}',method='POST',headers={'Content-Type':'application/json'})
try: urllib.request.urlopen(r); sys.exit(1)
except urllib.error.HTTPError as e: sys.exit(0 if e.code in (400,403) else 2)\" && ! docker exec dfr-wA test -e /srv/dfr/data/Pirate"

echo "== 5. État final =="
sleep 8
step "arbres A et B identiques (hors dossier interne)" "[ \"\$(docker exec dfr-wA bash -c 'cd /srv/dfr/data && find . -path ./.dfr -prune -o -print | sort')\" = \"\$(docker exec dfr-wB bash -c 'cd /srv/dfr/data && find . -path ./.dfr -prune -o -print | sort')\" ]"
for n in A B; do step "file d'attente vide sur $n, aucun conflit ouvert" "docker exec dfr-w$n bash -c 'dfr-ctl status | grep -q \"\\\"queue\\\": 0\" && ! dfr-ctl conflicts | grep -q \"\\\"status\\\": \\\"open\\\"\"'"; done
step "aucun worker web tué, aucune erreur de page" "! docker exec dfr-wA journalctl -u dfr-web --no-pager | grep -q 'terminated due to signal'"
docker rm -f dfr-wA dfr-wB >/dev/null; rm -rf "$src" "$ctx"
echo "== Bilan : $((total-fail))/$total contrôles réussis =="
exit $((fail>0))
