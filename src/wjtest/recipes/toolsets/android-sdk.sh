# The Android SDK in /opt/android-sdk: Google's command-line tools (the pinned download), then with
# their sdkmanager platform-tools and a platform with its build-tools. sdkmanager wants Google's
# Android SDK licence accepted, which it is here: wjtest builds a layer with this toolset only
# once the user has accepted it on this computer (its `accept` in toolsets.toml, licenses.py).
. ./lib.sh
SDK=/opt/android-sdk
PLATFORM=36
BUILD_TOOLS=36.0.0
fetch tools.zip
mkdir -p "$SDK/cmdline-tools"
rm -rf "$SDK/cmdline-tools/latest" "$SDK/cmdline-tools/cmdline-tools"
unzip -q tools.zip -d "$SDK/cmdline-tools"
mv "$SDK/cmdline-tools/cmdline-tools" "$SDK/cmdline-tools/latest"
sdk() { yes | "$SDK/cmdline-tools/latest/bin/sdkmanager" --sdk_root="$SDK" "$@" >/dev/null; }
sdk --licenses
echo "wjtest: toolset $ID: platform-tools, platforms;android-$PLATFORM, build-tools;$BUILD_TOOLS" >&2
sdk --install "platform-tools" "platforms;android-$PLATFORM" "build-tools;$BUILD_TOOLS"
# Writable by every user: a project's Gradle build installs the platforms and build-tools it asks
# for when they aren't these (the licence is accepted already).
chmod -R a+rwX "$SDK"
