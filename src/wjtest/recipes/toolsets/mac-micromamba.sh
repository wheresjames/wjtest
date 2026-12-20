# micromamba (mamba-org/micromamba-releases): one binary, in $PREFIX/bin. Its root prefix stays
# the user's own (~/.local/share/mamba): /opt isn't theirs to write.
. ./mac-lib.sh
mkdir -p "$PREFIX/bin"
fetch "$PREFIX/bin/micromamba"
chmod 755 "$PREFIX/bin/micromamba"
chown -R root:wheel "$PREFIX"
chmod -R a+rX "$PREFIX"
