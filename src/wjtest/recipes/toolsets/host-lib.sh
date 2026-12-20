# Helpers for the installers into an environment on this computer (hostenvs.py), sourced by each:
# run as the user, in the environment (its tools and basic utilities on PATH), in an empty
# folder, given ID, VERSION, URL, SHA256, PREFIX (the toolset's folder in the environment),
# FAMILY and ARCH. Nothing is written outside PREFIX and that folder.
set -eu

# fetch <file>: $URL to <file>, refused unless its sha256 is $SHA256 (never run unchecked).
fetch() {
  [ -n "${SHA256:-}" ] || { echo "wjtest: toolset $ID: no checksum for $ARCH" >&2; exit 1; }
  echo "wjtest: toolset $ID $VERSION: $URL" >&2
  curl -fsSL --retry 5 -o "$1" "$URL"
  if command -v sha256sum >/dev/null 2>&1; then got=$(sha256sum "$1" | cut -d' ' -f1)
  else got=$(shasum -a 256 "$1" | cut -d' ' -f1); fi
  [ "$got" = "$SHA256" ] || {
    echo "wjtest: toolset $ID: $URL isn't what was pinned (sha256 $got, expected $SHA256)" >&2
    exit 1; }
}

# unzip_ <file> <folder>: a .zip into a folder (macOS's tar reads zip files; elsewhere unzip,
# from the toolset's conda packages).
unzip_() {
  mkdir -p "$2"
  if [ "$(uname -s)" = Darwin ]; then tar -xf "$1" -C "$2"; else unzip -q "$1" -d "$2"; fi
}

# free_port: the first even port of 5600-5680 that nothing on this computer listens on, nor on
# the one after it (an emulator's console port and its adb port). bash's /dev/tcp asks.
free_port() {
  p=5600
  while [ $p -le 5680 ]; do
    if ! bash -c ": </dev/tcp/127.0.0.1/$p" 2>/dev/null && ! bash -c ": </dev/tcp/127.0.0.1/$((p + 1))" 2>/dev/null; then
      echo $p
      return 0
    fi
    p=$((p + 2))
  done
  return 1
}
