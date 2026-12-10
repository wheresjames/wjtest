# uv (astral-sh/uv): its static (musl) release, in $PREFIX/bin.
. ./lib.sh
fetch uv.tar.gz
mkdir -p "$PREFIX/bin"
tar -xzf uv.tar.gz --strip-components=1 -C "$PREFIX/bin"
readable
