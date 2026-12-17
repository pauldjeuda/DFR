#!/usr/bin/env bash
# Scénario 9 (redémarrage systemd après crash) + interface web sous systemd, dans un conteneur où le .deb est installé et
# où systemd est le PID 1 (voir README.md : `docker run -d --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw ...`).
# Usage (dans le conteneur) : systemd_checks.sh
set -u
fail=0
ok()  { echo "OK    $*"; }
ko()  { echo "ECHEC $*"; fail=1; }
active() { [ "$(systemctl is-active "$1")" = active ]; }

for unit in dfr dfr-web; do
  systemctl is-enabled "$unit" >/dev/null 2>&1 && ok "$unit activé au démarrage" || ko "$unit non activé"
done
sleep 5
active dfr && ok "dfr actif après installation" || ko "dfr inactif"
active dfr-web && ok "dfr-web actif" || ko "dfr-web inactif"

# Le démon est relancé automatiquement après un kill -9, à plusieurs reprises (exigence F10).
for round in 1 2 3; do
  before=$(systemctl show -p MainPID --value dfr); kill -9 "$before"; start=$(date +%s); back=0
  for _ in $(seq 1 30); do
    sleep 1; now=$(systemctl show -p MainPID --value dfr)
    if active dfr && [ "$now" != "$before" ] && [ "$now" != 0 ]; then back=$(( $(date +%s) - start )); break; fi
  done
  if [ "$back" -gt 0 ] && [ "$back" -le 10 ]; then ok "crash $round : relancé en $back s"; else ko "crash $round : non relancé en 10 s"; fi
done
sleep 4
# Le contrôle fonctionne après les crashs (socket recréé).
dfr-ctl status >/dev/null 2>&1 && ok "dfr-ctl répond après les crashs" || ko "dfr-ctl ne répond pas"

# L'interface web sert réellement les pages (régression : gunicorn plantait ou ses workers étaient tués par le filtre).
python3 - <<'PY' && ok "interface web : 6 pages servies (HTTP 200)" || ko "interface web : page non servie"
import sys, urllib.request
for page in ("/", "/appareils", "/fichiers", "/activite", "/conflits", "/securite"):
    if urllib.request.urlopen("http://127.0.0.1:8080" + page, timeout=20).status != 200:
        sys.exit(1)
PY
active dfr-web && ok "dfr-web toujours actif" || ko "dfr-web tombé"
if journalctl -u dfr-web --no-pager 2>/dev/null | grep -q "terminated due to signal"; then ko "workers web tués par un signal"; else ok "aucun worker web tué"; fi
exit $fail
