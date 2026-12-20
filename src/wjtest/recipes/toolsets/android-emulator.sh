# The Android emulator and a device, in the SDK android-sdk put in /opt/android-sdk: the emulator,
# an x86_64 Google APIs system image of Android $VERSION, and for the machine's user an AVD
# (wjtest-$VERSION, the default preset's) booted once without a window, so its snapshot (default_boot) holds
# a clean, booted device. Every start loads that snapshot read-only (emulator -read-only): each
# lease starts from the same device in seconds, and nothing it does is kept. It runs on /dev/kvm,
# which a VM has through nested virtualization: not in a container. Google's licence is accepted
# by the user before wjtest builds it (its `accept` in toolsets.toml).
. ./lib.sh
SDK=/opt/android-sdk
API=$VERSION
IMAGE="system-images;android-$API;google_apis;x86_64"
AVD="wjtest-$API"
USER_=${WJTEST_USER:-tester}
[ -e /dev/kvm ] || {
  echo "wjtest: toolset $ID: no /dev/kvm here: the emulator needs a VM with nested virtualization (not a container)" >&2
  exit 1; }
echo "wjtest: toolset $ID: emulator, $IMAGE" >&2
yes | "$SDK/cmdline-tools/latest/bin/sdkmanager" --sdk_root="$SDK" --install emulator "$IMAGE" >/dev/null
chmod -R a+rwX "$SDK"
getent group kvm >/dev/null && usermod -aG kvm "$USER_"
# As the user, in a login shell (the kvm group, its home): the toolset's make script ($MAKE,
# the one every other preset's device is made with), with the default preset's hardware.
install -m 0644 "./$MAKE" /tmp/wjtest-make-device.sh
su - "$USER_" -s /bin/sh -c "
set -eu
export ANDROID_HOME=$SDK ANDROID_SDK_ROOT=$SDK PATH=$SDK/platform-tools:$SDK/emulator:$SDK/cmdline-tools/latest/bin:\$PATH
# In a VM the emulator runs under nested virtualisation, and its window would open behind a
# dialog saying so until someone answers it.
mkdir -p \"\$HOME/.config/Android Open Source Project\"
printf '[General]\nshowNestedWarning=false\n' >\"\$HOME/.config/Android Open Source Project/Emulator.conf\"
AVD=$AVD AVD_HOME=\$HOME/.android/avd API=$API PORT=5554 DEVICE=$DEVICE MEMORY=$MEMORY CPUS=$CPUS STORAGE=$STORAGE \\
  WIDTH=$WIDTH HEIGHT=$HEIGHT DENSITY=$DENSITY sh /tmp/wjtest-make-device.sh >/dev/null
adb kill-server >/dev/null 2>&1 || true
"
rm -f /tmp/wjtest-make-device.sh
