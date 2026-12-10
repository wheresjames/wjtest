# conda, from Miniforge (conda-forge/miniforge: conda-forge's channel, no commercial terms),
# installed in $PREFIX. Only condabin goes on PATH (conda, not the base's python); the base
# isn't the user's to write, so their environments go in ~/.conda/envs.
. ./lib.sh
fetch miniforge.sh
bash miniforge.sh -b -p "$PREFIX"
"$PREFIX/bin/conda" clean -afy >/dev/null
readable
