# wjtest's toolset installers' helpers, sourced by each: run as root in a
# container's base build, given ID, VERSION, URL, SHA256, PREFIX (/opt/<id>), FAMILY and ARCH.
set -eu

# fetch <file>: $URL to <file>, refused unless its sha256 is $SHA256 (never run unchecked).
fetch() {
  [ -n "${SHA256:-}" ] || { echo "wjtest: toolset $ID: no checksum for $ARCH" >&2; exit 1; }
  echo "wjtest: toolset $ID $VERSION: $URL" >&2
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 5 -o "$1" "$URL"
  elif command -v wget >/dev/null 2>&1; then wget -q -O "$1" "$URL"
  else python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$URL" "$1"; fi
  echo "$SHA256  $1" | sha256sum -c - >/dev/null 2>&1 || {
    echo "wjtest: toolset $ID: $URL isn't what was pinned (sha256 $(sha256sum "$1" | cut -d' ' -f1), expected $SHA256)" >&2
    exit 1; }
}

# readable: what's under $PREFIX usable by every user (containers run as the host user's uid).
readable() { chmod -R a+rX "$PREFIX"; }
