# vcpkg: microsoft/vcpkg at the release $VERSION (commit $COMMIT, checked), with its history (a
# project's builtin-baseline needs it), and its own program from bootstrap-vcpkg (which checks it).
. ./mac-lib.sh
echo "wjtest: toolset $ID $VERSION: https://github.com/microsoft/vcpkg" >&2
git clone -q https://github.com/microsoft/vcpkg "$PREFIX"
git -C "$PREFIX" -c advice.detachedHead=false checkout -q "$COMMIT"
[ "$(git -C "$PREFIX" rev-parse HEAD)" = "$COMMIT" ] || { echo "wjtest: toolset $ID: $VERSION isn't commit $COMMIT" >&2; exit 1; }
"$PREFIX/bootstrap-vcpkg.sh" -disableMetrics
# pkg-config, which vcpkg needs on macOS and can't fetch there itself: Homebrew's, as vcpkg says.
(cd / && sudo -H -u "$WJTEST_USER" env HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1 /opt/homebrew/bin/brew install --quiet pkgconf)
# The user's, as Homebrew's is: vcpkg builds libraries in it, and its git reads it (git refuses
# a folder of another owner's).
chown -R "$WJTEST_USER" "$PREFIX"
