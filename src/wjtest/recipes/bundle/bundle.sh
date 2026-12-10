# wjtest-bundle [-s DIR]... PROGRAM...: the libraries each program links that a fresh machine
# doesn't have, put beside it, so its folder runs on one.
#   Linux: into lib/ beside each program, found through its RPATH ($ORIGIN/lib; patchelf).
#     What a fresh machine has: the soname list in $WJTEST_BUNDLE_HAVE (a file: a container
#     target's own image), else the libraries every desktop has ($WJTEST_BUNDLE_DESKTOP, a regex).
#     Never: what must come from the user's system ($WJTEST_BUNDLE_NEVER, a regex: libGL, ...).
#   macOS: dylibbundler into libs/ beside them (@executable_path/libs), then signed again (ad hoc).
#   Both: an sdl2-compat SDL2 gets the SDL3 it opens by name, beside it.
# -s DIR: look for libraries there too (a build's own, not installed).
set -e
say() { printf 'wjtest-bundle: %s\n' "$*" >&2; }
search=""
while [ $# -gt 0 ]; do
  case "$1" in
    -s) search="${search:+$search:}$(cd "$2" && pwd)"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0" 2>/dev/null; exit 0 ;;
    --) shift; break ;;
    -*) say "unknown option $1"; exit 2 ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || { say "name the programs to bundle"; exit 2; }
for p in "$@"; do [ -f "$p" ] || { say "$p: no such program"; exit 1; }; done

if [ "$(uname -s)" = Darwin ]; then
  command -v dylibbundler >/dev/null || { say 'needs dylibbundler: [packages] brew = ["dylibbundler"]'; exit 1; }
  # An rpath twice in one file (dylibbundler adds its own to one that has it): macOS 15's dyld
  # refuses to load the file ("duplicate LC_RPATH"). Each removed until one is left.
  uniq_rpaths() {
    otool -l "$1" | awk '$1 == "cmd" && $2 == "LC_RPATH" { getline; getline; print $2 }' | sort | uniq -d |
      while read -r r; do
        while [ "$(otool -l "$1" | awk -v r="$r" '$1 == "path" && $2 == r' | wc -l)" -gt 1 ]; do
          install_name_tool -delete_rpath "$r" "$1"
        done
      done
  }
  sargs=""
  for s in $(echo "$search" | tr ':' ' '); do sargs="$sargs -s $s"; done
  # A folder at a time, with all of its programs: their libraries in one libs/.
  for d in $(for p in "$@"; do dirname "$p"; done | sort -u); do
    xs=""
    for p in "$@"; do if [ "$(dirname "$p")" = "$d" ]; then xs="$xs -x $p"; fi; done
    say "$d:$(echo "$xs" | sed 's/ -x / /g'): libraries into $d/libs"
    # It asks where a library is when it can't find one: answered with quit, the run fails.
    echo quit | dylibbundler -of -cd -b $xs -d "$d/libs/" -p @executable_path/libs/ $sargs >&2
    if [ -d "$d/libs" ]; then
      for l in "$d"/libs/libSDL2*.dylib; do
        if [ ! -f "$l" ] || ! grep -aq libSDL3 "$l" || [ -f "$d/libs/libSDL3.dylib" ]; then continue; fi
        s3=""
        command -v brew >/dev/null && s3="$(brew --prefix sdl3 2>/dev/null)/lib/libSDL3.0.dylib"
        [ -f "$s3" ] || { say "$l is sdl2-compat, which opens SDL3: brew = [\"sdl3\"]"; exit 1; }
        cp "$s3" "$d/libs/libSDL3.dylib"
        chmod u+w "$d/libs/libSDL3.dylib"
        install_name_tool -id @loader_path/libSDL3.dylib "$d/libs/libSDL3.dylib"
        say "SDL3 beside sdl2-compat's SDL2"
      done
      chmod u+w "$d"/libs/*
      for l in "$d"/libs/*; do uniq_rpaths "$l"; done
      codesign --force -s - "$d"/libs/* >&2
    fi
    for p in "$@"; do if [ "$(dirname "$p")" = "$d" ]; then uniq_rpaths "$p"; fi; done
    for p in "$@"; do if [ "$(dirname "$p")" = "$d" ]; then codesign --force -s - "$p" >&2; fi; done
  done
  exit 0
fi

command -v patchelf >/dev/null || { say 'needs patchelf: packages = ["patchelf"]'; exit 1; }
# Never bundled, whatever this machine has: the C library and loader, and what must match the
# user's drivers and system (OpenGL, Vulkan, the GPU's, sound, X11/Wayland). wjtest passes
# pkgcheck.NEVER_BUNDLE_LINUX; this default is the same list's core.
never() {
  echo "$1" | grep -Eq "${WJTEST_BUNDLE_NEVER:-^(ld-linux.*|libc|libm|libdl|libpthread|librt|libresolv|libgcc_s|libGL|libGLX|libGLdispatch|libOpenGL|libEGL|libGLESv2|libvulkan|libdrm|libgbm|libasound|libpulse|libX11|libxcb|libwayland-(client|egl|cursor))\.so}"
}
have() {
  never "$1" && return 0
  if [ -n "$WJTEST_BUNDLE_HAVE" ] && [ -f "$WJTEST_BUNDLE_HAVE" ]; then
    grep -qxF "$1" "$WJTEST_BUNDLE_HAVE"
  else
    echo "$1" | grep -Eq "${WJTEST_BUNDLE_DESKTOP:-^(ld-linux.*|libc|libm|libdl|libpthread|librt|libgcc_s|libstdc\+\+)\.so}"
  fi
}
for p in "$@"; do
  lib="$(dirname "$p")/lib"
  mkdir -p "$lib"
  out=$(LD_LIBRARY_PATH="$search${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ldd "$p") || { say "$p: ldd failed"; exit 1; }
  miss=$(echo "$out" | awk '$2 == "=>" && $3 == "not" {print $1}')
  [ -z "$miss" ] || { say "$p: not found here: $miss"; exit 1; }
  n=0
  for pair in $(echo "$out" | awk '$2 == "=>" && $3 ~ /^\// {print $1 "=" $3}'); do
    name=${pair%%=*}; path=${pair#*=}
    have "$name" && continue
    cp -L "$path" "$lib/$name"
    n=$((n + 1))
    # sdl2-compat opens SDL3 by name: it goes too, when a fresh machine hasn't it.
    case "$name" in libSDL2-2.0.so*)
      if grep -aq libSDL3 "$path" && ! have libSDL3.so.0; then
        s3=$(ldconfig -p | awk '/libSDL3\.so\.0 / {print $NF; exit}')
        [ -n "$s3" ] && cp -L "$s3" "$lib/libSDL3.so.0" && n=$((n + 1))
      fi ;;
    esac
  done
  # DT_RPATH (not RUNPATH): the libraries in lib/ find each other through it too.
  patchelf --force-rpath --set-rpath '$ORIGIN/lib' "$p"
  say "$p: $n librar$( [ $n = 1 ] && echo y || echo ies) into $lib"
  rmdir "$lib" 2>/dev/null || true
done
