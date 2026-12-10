# Spack (spack/spack): its release tarball in $PREFIX. Spack installs into its own tree, so
# that's writable by every user: a container is a throwaway machine.
. ./lib.sh
fetch spack.tar.gz
mkdir -p "$PREFIX"
tar -xzf spack.tar.gz --strip-components=1 -C "$PREFIX"
chmod -R a+rwX "$PREFIX"
