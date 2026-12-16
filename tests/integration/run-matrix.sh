#!/usr/bin/env bash
# Lance la qualification sur Debian 12/13 et Ubuntu 22.04/24.04 (conteneurs privilégiés : montage tmpfs et réglage inotify).
# Usage : scripts/build-deb.sh && bash tests/integration/run-matrix.sh [image...]
# NON EXÉCUTÉ dans l'environnement de travail (pas de démon Docker) : à valider sur un hôte Docker.
set -euo pipefail
cd "$(dirname "$0")/../.."
debs=(build/dfr_*_all.deb)
deb=${debs[${#debs[@]}-1]}
images=("$@")
[ ${#images[@]} -gt 0 ] || images=(debian:12 debian:13 ubuntu:22.04 ubuntu:24.04)
status=0
for image in "${images[@]}"; do
  tag="dfr-qualif-${image//[:.]/-}"
  echo "=== $image ==="
  docker build -q -f tests/integration/Dockerfile --build-arg BASE="$image" --build-arg DEB_PACKAGE="$deb" -t "$tag" . >/dev/null
  if docker run --rm --privileged "$tag"; then echo "OK   $image"; else echo "ÉCHEC $image"; status=1; fi
done
exit $status
