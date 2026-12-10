#!/bin/sh
# A release's files on a fresh Linux machine (wjtest.toml's release-check-linux; tools/release-check
# puts them in release/): the checksums, install.sh from the source package, the wheel in a fresh
# venv, and the daemon starting and stopping.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
rel="$root/release"
cd "$rel"
sdist=$(ls wjtest-*.tar.gz)
whl=$(ls wjtest-*-py3-none-any.whl)
v=${sdist#wjtest-}; v=${v%.tar.gz}
ok() { printf '  ✓ %s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }

step "checksums (SHA256SUMS)"
while read -r sum name; do
    [ -f "$name" ] || continue                      # the Windows setup program isn't copied here
    [ "$(sha256sum "$name" | cut -d' ' -f1)" = "$sum" ] || { echo "$name: not the file SHA256SUMS names" >&2; exit 1; }
    ok "$name"
done < SHA256SUMS

step "install.sh from the source package"
sh "$root/tools/install.sh" --source "file://$rel/$sdist" --no-service --no-doctor
wj="$HOME/.local/bin/wjtest"
got=$("$wj" --version)
[ "$got" = "wjtest $v" ] || { echo "installed wjtest says '$got', not 'wjtest $v'" >&2; exit 1; }
ok "$got"
"$wj" help >/dev/null && ok "wjtest help"
"$wj" doctor || true                                # names what this machine lacks: not a failure here
ok "wjtest doctor ran"

step "the daemon"
"$wj" daemon start
"$wj" daemon status
"$wj" daemon stop
ok "wjtestd started, answered and stopped"

step "the wheel in a fresh venv"
uv="$HOME/.local/bin/uv"
venv=$(mktemp -d)/venv
"$uv" venv --quiet --python 3.11 "$venv"
"$uv" pip install --quiet --python "$venv/bin/python" "$rel/$whl"
got=$("$venv/bin/wjtest" --version)
[ "$got" = "wjtest $v" ] || { echo "the wheel's wjtest says '$got'" >&2; exit 1; }
ok "$whl: $got"

printf '\nrelease-check-linux: wjtest %s passed\n' "$v"
