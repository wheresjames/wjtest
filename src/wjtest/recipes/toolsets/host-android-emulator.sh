# The Android emulator and a device in an environment on this computer, in the SDK android-sdk
# put there ($ANDROID_HOME): the emulator, a Google APIs system image of Android $VERSION for
# this computer's architecture, and an AVD (wjtest-$VERSION, the default preset's, in
# $ANDROID_AVD_HOME) booted once without a window by the toolset's make script, so its snapshot
# (default_boot) holds a clean, booted device.
# Every start loads that snapshot read-only (emulator -read-only): a device in seconds, nothing
# it does kept. As the user; it needs the computer's hardware acceleration (Apple's
# Hypervisor.framework, or KVM), which -accel-check reports on. The device's own adb server is
# wjtest's (ANDROID_ADB_SERVER_PORT), its console port above the ones an adb server looks at by
# itself: the user's own adb never sees it. HOME is a folder of wjtest's (beside
# ANDROID_USER_HOME): adb and the emulator keep files in ~/.android and ~ regardless.
. ./host-lib.sh
HOME="$(dirname "$ANDROID_USER_HOME")/home"
export HOME
mkdir -p "$HOME"
API=$VERSION
case "$ARCH" in arm64) ABI=arm64-v8a ;; *) ABI=x86_64 ;; esac
IMAGE="system-images;android-$API;google_apis;$ABI"
AVD="wjtest-$API"
echo "wjtest: toolset $ID: emulator, $IMAGE" >&2
yes | sdkmanager --sdk_root="$ANDROID_HOME" --install emulator "$IMAGE" >/dev/null
if ! accel=$(emulator -accel-check 2>&1); then
  echo "wjtest: toolset $ID: the emulator can't use this computer's hardware acceleration:" >&2
  echo "$accel" >&2
  exit 1
fi
mkdir -p "$ANDROID_AVD_HOME" "$ANDROID_USER_HOME"
port=$(free_port) || { echo "wjtest: toolset $ID: no free port for the emulator (5600-5681)" >&2; exit 1; }
echo "wjtest: toolset $ID: the device's first boot, for its snapshot (emulator-$port)" >&2
# The toolset's make script ($MAKE), with the default preset's hardware (DEVICE, MEMORY, ...):
# the same one every other preset's device is made with.
if ! AVD="$AVD" AVD_HOME="$ANDROID_AVD_HOME" API="$API" PORT="$port" sh "./$MAKE" >/dev/null; then
  adb kill-server >/dev/null 2>&1 || true
  echo "wjtest: toolset $ID: the device couldn't be made" >&2
  exit 1
fi
adb kill-server >/dev/null 2>&1 || true
