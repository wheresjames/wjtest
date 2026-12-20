# The Android SDK in an environment on this computer: Google's command-line tools (the pinned
# download) in $PREFIX, then with their sdkmanager platform-tools and a platform with its
# build-tools. As the user; the JDK is the environment's (java). sdkmanager wants Google's
# Android SDK licence accepted, which it is here: wjtest builds an environment with this
# toolset only once the user has accepted it on this computer (`accept`, licenses.py).
. ./host-lib.sh
PLATFORM=36
BUILD_TOOLS=36.0.0
fetch tools.zip
rm -rf "$PREFIX/cmdline-tools"
unzip_ tools.zip "$PREFIX/cmdline-tools"
mv "$PREFIX/cmdline-tools/cmdline-tools" "$PREFIX/cmdline-tools/latest"
sdk() { yes | "$PREFIX/cmdline-tools/latest/bin/sdkmanager" --sdk_root="$PREFIX" "$@" >/dev/null; }
sdk --licenses
echo "wjtest: toolset $ID: platform-tools, platforms;android-$PLATFORM, build-tools;$BUILD_TOOLS" >&2
sdk --install "platform-tools" "platforms;android-$PLATFORM" "build-tools;$BUILD_TOOLS"
