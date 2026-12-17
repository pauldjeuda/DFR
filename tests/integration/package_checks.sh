#!/usr/bin/env bash
# Scénarios 10 (mise à jour du paquet) et 14 (accès au dossier partagé, groupe « dfr »), dans un conteneur où le .deb est
# DÉJÀ installé. Usage : package_checks.sh /chemin/dfr.deb   (le même .deb sert à fabriquer une version supérieure).
# Détruit rien d'autre que ce conteneur : à lancer uniquement dans un conteneur jetable.
set -u
deb=${1:?usage: package_checks.sh dfr.deb}
fail=0
ok()  { echo "OK    $*"; }
ko()  { echo "ECHEC $*"; fail=1; }
check() { local label=$1; shift; if "$@"; then ok "$label"; else ko "$label"; fi; }

# --- Scénario 14 : droits sur le dossier partagé -------------------------------------------------------------------
check "groupe dfr présent" getent group dfr
check "dossier partagé en 2775 dfr:dfr" test "$(stat -c '%a %U:%G' /srv/dfr/data)" = "2775 dfr:dfr"
useradd -m -s /bin/bash alice
dpkg -i "$deb" >/dev/null 2>&1   # la configuration du paquet ajoute les comptes humains existants au groupe dfr
check "alice (compte existant à l'installation) est dans le groupe dfr" bash -c "id -nG alice | tr ' ' '\n' | grep -qx dfr"
useradd -m -s /bin/bash bob       # créé après : n'est pas dans le groupe
check "bob n'est pas dans le groupe dfr" bash -c "! id -nG bob | tr ' ' '\n' | grep -qx dfr"
check "alice peut écrire dans le dossier partagé" su alice -s /bin/bash -c 'sg dfr -c "echo salut > /srv/dfr/data/alice.txt"'
check "le fichier d'alice appartient au groupe dfr (setgid)" test "$(stat -c %G /srv/dfr/data/alice.txt)" = dfr
check "bob peut lire le dossier partagé" su bob -s /bin/bash -c 'cat /srv/dfr/data/alice.txt >/dev/null'
if su bob -s /bin/bash -c 'echo non > /srv/dfr/data/bob.txt' 2>/dev/null; then ko "bob (hors groupe) ne doit PAS pouvoir écrire"; else ok "bob (hors groupe) ne peut pas écrire"; fi
if su bob -s /bin/bash -c 'ls /var/lib/dfr' >/dev/null 2>&1; then ko "bob ne doit pas lire l'état interne /var/lib/dfr"; else ok "état interne /var/lib/dfr illisible hors groupe"; fi

# --- Scénario 10 : mise à jour conserve l'état -------------------------------------------------------------------
echo "# modification locale" >> /etc/dfr/dfr.conf
node_before=$(grep -m1 -i '^node_id' /etc/dfr/dfr.conf || true)
echo "clé-factice" > /var/lib/dfr/tls/marqueur; chown dfr:dfr /var/lib/dfr/tls/marqueur
echo "mon document" > /srv/dfr/data/document.txt
work=$(mktemp -d); dpkg-deb -R "$deb" "$work/pkg"
sed -i 's/^Version: .*/Version: 99.0.0/' "$work/pkg/DEBIAN/control"
dpkg-deb -b "$work/pkg" "$work/dfr-99.deb" >/dev/null
if dpkg -i "$work/dfr-99.deb" >"$work/upgrade.log" 2>&1; then ok "mise à jour vers 99.0.0 sans erreur"; else ko "mise à jour échouée : $(tail -3 "$work/upgrade.log")"; fi
check "version installée = 99.0.0" test "$(dpkg-query -W -f='${Version}' dfr)" = 99.0.0
check "configuration locale conservée" grep -q '^# modification locale' /etc/dfr/dfr.conf
check "identifiant du nœud inchangé" test "$(grep -m1 -i '^node_id' /etc/dfr/dfr.conf || true)" = "$node_before"
check "clés/état TLS conservés" test "$(cat /var/lib/dfr/tls/marqueur 2>/dev/null)" = "clé-factice"
check "fichiers de l'utilisateur intacts" test "$(cat /srv/dfr/data/document.txt)" = "mon document"
check "droits du dossier partagé conservés" test "$(stat -c '%a %U:%G' /srv/dfr/data)" = "2775 dfr:dfr"
# Retrait (sans purge) puis purge : les fichiers de l'utilisateur ne sont jamais supprimés.
dpkg -r dfr >/dev/null 2>&1
check "après retrait : état conservé" test -f /var/lib/dfr/tls/marqueur
dpkg -P dfr >/dev/null 2>&1
check "après purge : fichiers de l'utilisateur conservés" test "$(cat /srv/dfr/data/document.txt 2>/dev/null)" = "mon document"
check "après purge : état interne supprimé" test ! -e /var/lib/dfr
exit $fail
