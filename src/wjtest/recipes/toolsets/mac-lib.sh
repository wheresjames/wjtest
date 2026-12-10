# Helpers for the macOS tool installers, sourced by each: run as root, in an
# empty folder, given ID, VERSION, URL, SHA256, PREFIX (/opt/<id>), FAMILY, ARCH and STRIP.
set -eu
PATH=/usr/bin:/bin:/usr/sbin:/sbin

# fetch <file>: $URL to <file>, refused unless its sha256 is $SHA256 (never run unchecked).
fetch() {
  [ -n "${SHA256:-}" ] || { echo "wjtest: toolset $ID: no checksum for $ARCH" >&2; exit 1; }
  echo "wjtest: toolset $ID $VERSION: $URL" >&2
  curl -fsSL --retry 5 -o "$1" "$URL"
  got=$(shasum -a 256 "$1" | cut -d' ' -f1)
  [ "$got" = "$SHA256" ] || {
    echo "wjtest: toolset $ID: $URL isn't what was pinned (sha256 $got, expected $SHA256)" >&2
    exit 1; }
}

# unpack <file>: a .zip or .tar.gz into $PREFIX (macOS's tar reads both), without its $STRIP
# outer folders, usable by every user.
unpack() {
  mkdir -p "$PREFIX"
  tar -xf "$1" --strip-components="$STRIP" -C "$PREFIX"
  chown -R root:wheel "$PREFIX"
  chmod -R a+rX "$PREFIX"
}
