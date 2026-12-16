#!/bin/sh
# wjtest run --check-formula: a Homebrew formula checked the way Homebrew's own CI and a tap's
# users would meet it, on the run's source: a source archive of the run's folder shaped like
# GitHub's (one top folder), or $FORMULA_SOURCE (a file or pattern: an archive the run built);
# a tap of its own (wjtest/check) holding the formula, its url and sha256 pointed at that
# archive; then install --build-from-source, test, linkage --test, style and audit --strict;
# uninstalled and untapped at the end, whatever happened.
#   FORMULA          the formula's path in the source (Formula/name.rb)
#   FORMULA_SOURCE   optional: the archive to use instead
set -eu
fail() { printf 'check-formula: %s\n' "$*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }

f=${FORMULA:?}
[ -f "$f" ] || fail "no $f in the run's folder"
[ -x /opt/homebrew/bin/brew ] || fail "no Homebrew here: add the homebrew toolset (--toolsets homebrew)"
eval "$(/opt/homebrew/bin/brew shellenv)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ENV_HINTS=1
name=$(basename "$f" .rb)
url=$(awk -F'"' '/^  url "/ { print $2; exit }' "$f")
[ -n "$url" ] || fail "$f has no url line (  url \"...\")"
file=$(basename "${url%%\?*}")                   # its name, so brew reads the same version from it
tmp=$(mktemp -d)
tap=wjtest/check
cleanup() {
    brew uninstall --force "$tap/$name" >/dev/null 2>&1 || true
    brew untap "$tap" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT

step "the source archive"
if [ -n "${FORMULA_SOURCE:-}" ]; then
    # shellcheck disable=SC2086 # a pattern, on purpose
    src=$(ls -d $FORMULA_SOURCE 2>/dev/null | head -1)
    [ -n "$src" ] && [ -f "$src" ] || fail "nothing matches $FORMULA_SOURCE"
    cp "$src" "$tmp/$file"
    echo "$src, as $file"
else
    # As GitHub's: one top folder holding the source; its own files only (.git and .wjtest left out).
    tar -czf "$tmp/$file" --exclude ./.git --exclude ./.wjtest -s ",^\.,$name-src," .
    echo "the run's folder, as $file"
fi
sum=$(shasum -a 256 "$tmp/$file" | cut -d' ' -f1)

step "a tap of its own ($tap)"
brew untap "$tap" >/dev/null 2>&1 || true
brew tap-new --no-git "$tap" >/dev/null
dir=$(brew --repo "$tap")
# The formula with its first url and sha256 lines (its own, before any resource's) pointed at
# the archive.
awk -v url="  url \"file://$tmp/$file\"" -v sha="  sha256 \"$sum\"" '
    !u && /^  url "/ { print url; u = 1; next }
    !s && /^  sha256 "/ { print sha; s = 1; next }
    { print }' "$f" > "$dir/Formula/$name.rb"
brew trust --formula "$tap/$name" >/dev/null 2>&1 || true
echo "$tap/$name: url file://$tmp/$file, sha256 $sum"

step "brew install --build-from-source"
brew install --build-from-source "$tap/$name"
step "brew test"
brew test "$tap/$name"
step "brew linkage --test"
brew linkage --test "$tap/$name"
step "brew style"
brew style "$tap/$name"
step "brew audit --strict"
brew audit --strict "$tap/$name"
step "brew uninstall"
brew uninstall "$tap/$name"
printf '\ncheck-formula: %s passed (install, test, linkage, style, audit, uninstall)\n' "$name"
