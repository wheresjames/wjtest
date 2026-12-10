# Audio for a container session (sourced by session.sh): a PulseAudio server with a null
# sink as the default output, so what plays has somewhere to go and its monitor can be
# captured exactly as on a desktop.
#
# PulseAudio rather than PipeWire here: it needs no session manager and starts reliably
# in a bare container; apps speak the PulseAudio protocol to either.

start_audio() {
  if ! command -v pulseaudio >/dev/null && command -v pipewire-pulse >/dev/null; then
    start_pipewire
    return
  fi
  pulseaudio -n --daemonize=yes --exit-idle-time=-1 --log-target=file:"$WJTEST_LOGS/pulseaudio.log" \
    --load="module-native-protocol-unix" \
    --load="module-null-sink sink_name=wjtest sink_properties=device.description=wjtest" \
    --load="module-always-sink" || { echo "session: pulseaudio failed" >&2; return 1; }
  for _ in $(seq 50); do pactl info >/dev/null 2>&1 && break; sleep 0.1; done
  pactl set-default-sink wjtest
}

# Where there's no PulseAudio daemon (openSUSE Leap 16): PipeWire, its session manager and its
# PulseAudio server, then the same null sink through pactl.
start_pipewire() {
  pipewire >"$WJTEST_LOGS/pipewire.log" 2>&1 &
  sleep 0.3
  wireplumber >"$WJTEST_LOGS/wireplumber.log" 2>&1 &
  pipewire-pulse >"$WJTEST_LOGS/pipewire-pulse.log" 2>&1 &
  for _ in $(seq 50); do pactl info >/dev/null 2>&1 && break; sleep 0.1; done
  pactl info >/dev/null 2>&1 || { echo "session: pipewire-pulse failed" >&2; return 1; }
  pactl load-module module-null-sink sink_name=wjtest sink_properties=device.description=wjtest >/dev/null
  pactl set-default-sink wjtest
}
