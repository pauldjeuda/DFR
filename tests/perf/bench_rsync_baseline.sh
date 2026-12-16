#!/bin/bash
# Référence « ancien transport » (v0.1.0 : rsync sur SSH, ControlMaster) pour comparer avec bench_transport.py.
# Lance un sshd JETABLE sur 127.0.0.1:2222 (clés temporaires, aucun fichier système modifié), puis l'arrête.
# Usage : tests/perf/bench_rsync_baseline.sh [GIB=1] [SMALL=1000]
set -euo pipefail
GIB=${1:-1}; SMALL=${2:-1000}
T=$(mktemp -d /tmp/dfr-rsync-bench.XXXXXX)
cleanup() { [ -n "${SSHD_PID:-}" ] && kill "$SSHD_PID" 2>/dev/null || true; rm -rf "$T"; }
trap cleanup EXIT
ssh-keygen -q -t ed25519 -N "" -f "$T/host"; ssh-keygen -q -t ed25519 -N "" -f "$T/id"
cp "$T/id.pub" "$T/authorized_keys"; chmod 600 "$T/authorized_keys"
mkdir -p /run/sshd
/usr/sbin/sshd -D -e -p 2222 -h "$T/host" -o ListenAddress=127.0.0.1 -o PidFile="$T/pid" -o PermitRootLogin=yes \
  -o AuthorizedKeysFile="$T/authorized_keys" -o UsePAM=no -o StrictModes=no 2>"$T/sshd.log" &
SSHD_PID=$!
sleep 1
SSH="ssh -i $T/id -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ControlMaster=auto -o ControlPersist=60 -o ControlPath=$T/cm-%C"
mkdir -p "$T/src/petits" "$T/dst"
python3 - "$T/src" "$SMALL" <<'PY'
import os, sys
root, n = sys.argv[1], int(sys.argv[2])
for i in range(n):
    d = os.path.join(root, "petits", f"d{i % 20}"); os.makedirs(d, exist_ok=True)
    open(os.path.join(d, f"f{i}.txt"), "wb").write(os.urandom(2048 + (i * 37) % 8192))
PY
now() { date +%s.%N; }
stats() { grep -E "Total bytes sent" | tr -d ','; }
echo "| Scénario | Durée (s) | Octets émis |"; echo "|---|---:|---:|"
s=$(now); out=$(cd "$T/src" && find petits -type f -print0 | rsync -a --stats --partial --partial-dir=.dfr/tmp --relative --from0 --files-from=- -e "$SSH" ./ "root@127.0.0.1:$T/dst/" )
e=$(now); echo "| rsync seul, $SMALL petits fichiers (un lot) | $(printf '%.2f' "$(echo "$e - $s" | bc -l)") | $(echo "$out" | stats | awk '{print $NF}') |"
# coût d'un appel distant de l'ancien transport (ssh + démarrage de dfr-ctl), mesuré sur 20 appels
s=$(now); for _ in $(seq 20); do $SSH root@127.0.0.1 "python3 -c 'import dfr.cli' 2>/dev/null; true" >/dev/null; done; e=$(now)
per=$(echo "($e - $s) / 20" | bc -l)
echo "| un appel distant (ssh réutilisé + python), moyenne de 20 : $(printf '%.3f' "$per") s ; l'ancien transport en faisait 3 par fichier (begin-apply, hash, record) => $SMALL fichiers ≈ $(printf '%.0f' "$(echo "$per * 3 * $SMALL" | bc -l)") s en plus | - | - |"
BYTES=$(python3 -c "print(int($GIB * 1024**3))")
python3 - "$T/src/gros.bin" "$BYTES" <<'PY'
import os, sys
with open(sys.argv[1], "wb") as f:
    left = int(sys.argv[2])
    while left:
        c = os.urandom(min(left, 8 << 20)); f.write(c); left -= len(c)
PY
s=$(now); out=$(rsync -a --stats --partial -e "$SSH" "$T/src/gros.bin" "root@127.0.0.1:$T/dst/"); e=$(now)
echo "| rsync, 1 fichier de $GIB Gio (premier envoi) | $(printf '%.2f' "$(echo "$e - $s" | bc -l)") | $(echo "$out" | stats | awk '{print $NF}') |"
python3 - "$T/src/gros.bin" "$BYTES" <<'PY'
import os, sys
with open(sys.argv[1], "r+b") as f:
    f.seek(int(sys.argv[2]) // 2); f.write(os.urandom(1 << 20))
PY
s=$(now); out=$(rsync -a --stats --partial -e "$SSH" "$T/src/gros.bin" "root@127.0.0.1:$T/dst/"); e=$(now)
echo "| rsync, $GIB Gio, 1 Mio modifié (delta) | $(printf '%.2f' "$(echo "$e - $s" | bc -l)") | $(echo "$out" | stats | awk '{print $NF}') |"
