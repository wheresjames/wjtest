# pixi (prefix-dev/pixi): its static (musl) release, in $PREFIX/bin. Its own files stay the
# user's (~/.pixi).
. ./lib.sh
mkdir -p "$PREFIX/bin"
fetch pixi.tar.gz
tar -xzf pixi.tar.gz -C "$PREFIX/bin"
chmod 755 "$PREFIX/bin/pixi"
readable
