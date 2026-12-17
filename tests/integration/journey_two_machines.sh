#!/usr/bin/env bash
# Scénario 13 : parcours d'une personne non technique entre DEUX machines (deux conteneurs avec systemd et le .deb installé) :
# A affiche un code dans l'interface, B le saisit, un fichier déposé dans le dossier partagé de A apparaît sur B, visible
# dans l'interface de B. Navigateur réel (Playwright) lancé sur l'hôte dans l'espace réseau de chaque conteneur.
# Usage : journey_two_machines.sh IMAGE_SYSTEMD SORTIE_DIR   (NODE_PATH doit permettre `require("playwright")`)
set -u
image=${1:?image avec systemd}; out=${2:?dossier de sortie}; mkdir -p "$out"
here=$(cd "$(dirname "$0")" && pwd); fail=0
ok() { echo "OK    $*"; }; ko() { echo "ECHEC $*"; fail=1; }
docker network create dfrnet >/dev/null 2>&1 || true
for n in A B; do
  docker rm -f "dfr-j$n" >/dev/null 2>&1
  docker run -d --name "dfr-j$n" --hostname "ordi-$n" --network dfrnet --privileged --cgroupns=host \
    -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock "$image" >/dev/null
done
sleep 10
for n in A B; do
  # L'identifiant du nœud vient du nom de machine au moment de l'installation ; l'image est construite une fois pour deux
  # machines, on le fixe donc ici (sur une vraie machine chaque nom de machine est déjà distinct).
  docker exec "dfr-j$n" sed -i "s/^id = .*/id = ordi-${n,,}/" /etc/dfr/dfr.conf
  docker exec "dfr-j$n" systemctl restart dfr dfr-web
done
sleep 6
pa=$(docker inspect -f '{{.State.Pid}}' dfr-jA); pb=$(docker inspect -f '{{.State.Pid}}' dfr-jB)
ip_a=$(docker inspect -f '{{(index .NetworkSettings.Networks "dfrnet").IPAddress}}' dfr-jA)
res=$(nsenter -t "$pa" -n node "$here/journey.mjs" show "$out") && ok "A : le code s'affiche dans l'interface" || ko "A : code non affiché ($res)"
code=$(echo "$res" | sed -n 's/^CODE=//p')
[ -n "$code" ] || { echo "$res"; exit 1; }
res=$(nsenter -t "$pb" -n node "$here/journey.mjs" join "$out" "$ip_a" "$code") && ok "B : code saisi, « Appareil ajouté »" || ko "B : appairage échoué ($res)"
echo "dossier partagé de A" | docker exec -i dfr-jA tee /srv/dfr/data/Bonjour-de-A.txt >/dev/null
docker exec dfr-jA chown dfr:dfr /srv/dfr/data/Bonjour-de-A.txt
start=$(date +%s); got=0
for _ in $(seq 1 60); do
  if [ "$(docker exec dfr-jB cat /srv/dfr/data/Bonjour-de-A.txt 2>/dev/null)" = "dossier partagé de A" ]; then got=$(( $(date +%s) - start )); break; fi; sleep 1
done
[ "$got" -gt 0 ] && ok "le fichier de A arrive sur B en $got s (contenu identique)" || ko "le fichier de A n'est pas arrivé sur B en 60 s"
res=$(nsenter -t "$pb" -n node "$here/journey.mjs" files "$out" "Bonjour-de-A.txt") && ok "B : le fichier est visible dans l'interface" || ko "B : fichier absent de l'interface ($res)"
echo "$res" | grep -a "DEVICES_TEXT" | cut -c1-260
# Sens inverse : un fichier créé sur B arrive sur A.
echo "réponse de B" | docker exec -i dfr-jB tee /srv/dfr/data/Reponse-de-B.txt >/dev/null; docker exec dfr-jB chown dfr:dfr /srv/dfr/data/Reponse-de-B.txt
back=0; start=$(date +%s)
for _ in $(seq 1 60); do
  if [ "$(docker exec dfr-jA cat /srv/dfr/data/Reponse-de-B.txt 2>/dev/null)" = "réponse de B" ]; then back=$(( $(date +%s) - start )); break; fi; sleep 1
done
[ "$back" -gt 0 ] && ok "le fichier de B arrive sur A en $back s" || ko "le fichier de B n'est pas arrivé sur A"
# Une suppression se propage aussi.
docker exec dfr-jA rm /srv/dfr/data/Bonjour-de-A.txt
gone=0; start=$(date +%s)
for _ in $(seq 1 60); do
  docker exec dfr-jB test -e /srv/dfr/data/Bonjour-de-A.txt || { gone=$(( $(date +%s) - start )); break; }; sleep 1
done
[ "$gone" -gt 0 ] && ok "la suppression sur A se propage à B en $gone s" || ko "suppression non propagée"
docker rm -f dfr-jA dfr-jB >/dev/null
exit $fail
