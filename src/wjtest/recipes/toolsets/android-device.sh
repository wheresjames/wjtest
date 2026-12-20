# The android-emulator toolset's make script ([android-emulator.device] make): a device preset's
# AVD and its clean snapshot, in the android-emulator environment (ANDROID_HOME, the emulator and
# adb on PATH; the system image installed). The toolset's install script runs it for the default
# preset (the environment's own device); mobile/android.py (Device.start) for another the first
# time it's started where it isn't made yet. The AVD is created from the emulator's device
# definition, its hardware set, booted once without a window, given settings that make it
# steadier to test, then ended, which saves the snapshot every start loads.
#
#   AVD, AVD_HOME, API     the AVD's name, its folder, the Android API level (its system image)
#   DEVICE                 the device definition (avdmanager list device)
#   MEMORY, CPUS, STORAGE  MB, cores, GB
#   WIDTH, HEIGHT, DENSITY the screen (0: the definition's own)
#   PORT                   a free even console port for the first boot
set -eu
export ANDROID_AVD_HOME="$AVD_HOME"
case "$(uname -m)" in arm64|aarch64) ABI=arm64-v8a ;; *) ABI=x86_64 ;; esac
IMAGE="system-images;android-$API;google_apis;$ABI"
AVDMANAGER="$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager"
mkdir -p "$AVD_HOME"
log="$AVD_HOME/$AVD-first-boot.log"
echo no | "$AVDMANAGER" create avd -f -n "$AVD" -k "$IMAGE" -d "$DEVICE" >/dev/null
cfg="$AVD_HOME/$AVD.avd/config.ini"
set_cfg() {
  grep -v "^$1[ =]" "$cfg" >"$cfg.new" || true
  echo "$1=$2" >>"$cfg.new"
  mv "$cfg.new" "$cfg"
}
set_cfg hw.ramSize "${MEMORY}M"
set_cfg hw.cpu.ncore "$CPUS"
set_cfg disk.dataPartition.size "${STORAGE}G"
if [ "$WIDTH" -gt 0 ] && [ "$HEIGHT" -gt 0 ]; then
  set_cfg hw.lcd.width "$WIDTH"
  set_cfg hw.lcd.height "$HEIGHT"
fi
[ "$DENSITY" -gt 0 ] && set_cfg hw.lcd.density "$DENSITY"
serial="emulator-$PORT"
adb start-server >/dev/null 2>&1
emulator -avd "$AVD" -port "$PORT" -no-window -no-audio -no-boot-anim -gpu swiftshader_indirect -no-snapshot-load \
  </dev/null >"$log" 2>&1 &
pid=$!
n=0
until [ "$(adb -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; do
  n=$((n + 1))
  if [ $n -ge 600 ] || ! kill -0 "$pid" 2>/dev/null; then
    echo "the device didn't finish its first boot; the emulator's log ends:" >&2
    tail -20 "$log" >&2
    kill "$pid" 2>/dev/null || true
    exit 1
  fi
  sleep 1
done
for s in window_animation_scale transition_animation_scale animator_duration_scale; do
  adb -s "$serial" shell settings put global "$s" 0
done
adb -s "$serial" shell settings put global stay_on_while_plugged_in 7
adb -s "$serial" shell svc power stayon true
sleep 5
adb -s "$serial" emu kill >/dev/null 2>&1 || true
n=0
while kill -0 "$pid" 2>/dev/null && [ $n -lt 120 ]; do n=$((n + 1)); sleep 1; done
kill -9 "$pid" 2>/dev/null || true
[ -d "$AVD_HOME/$AVD.avd/snapshots/default_boot" ] || {
  echo "no snapshot was saved; the emulator's log ends:" >&2
  tail -20 "$log" >&2
  exit 1; }
rm -f "$log"
echo made
