"""Text to and from the clipboard of a machine's desktop session (the screen's clipboard menu):
only when asked, never kept in step. It goes in over SSH (a VM, a physical machine) or the
engine's exec (a container), as the desktop's own user, and never through a command line or a log.

How, by desktop: X11: xclip. Wayland: wl-clipboard, but GNOME through wjtest's Shell extension
(recipes/gnome), as GNOME lets no program without the focus have the clipboard. macOS: pbcopy and
pbpaste, in the session. Windows: Windows Forms, from a task in the session (wjtest-desktop.ps1),
as SSH's own sessions have another clipboard."""

from __future__ import annotations

import base64
import binascii
import secrets
import subprocess

LIMIT = 512 * 1024                # bytes of UTF-8, either way
TIMEOUT = 40                      # seconds, for all of it
MARK = "wjtest-clipboard:"        # the script's answer, among whatever a login prints

# Why it can't be done: the script's word -> what's shown.
WHY = {
    "no-session": "no desktop session is logged in there",
    "no-xclip": "xclip isn't installed there",
    "no-wl-clipboard": "wl-clipboard isn't installed there",
    "no-scripts": "wjtest's session scripts aren't installed there",
    "too-big": f"the clipboard holds more than {LIMIT // 1024} KiB of text",
    "failed": "its desktop session didn't answer",
}
MISSING = {"no-xclip", "no-wl-clipboard", "no-scripts"}      # what the wjtest tools install


class ClipboardError(RuntimeError):
    """What stopped it, for the person who asked. word: WHY's."""

    def __init__(self, word: str):
        super().__init__(WHY.get(word, WHY["failed"]))
        self.word = word


# do: state, set (the text's base64 in $data) or get.
LINUX = r'''say() { echo "wjtest-clipboard: $*"; }
[ -s "@ENV@" ] || { say no-session; exit 0; }
. "@ENV@"
shell="--session --dest org.wjtest.Shell --object-path /org/wjtest/Shell"
how=
case "${XDG_CURRENT_DESKTOP:-}" in *GNOME*)
  # shellcheck disable=SC2086
  if [ -n "${WAYLAND_DISPLAY:-}" ] && gdbus introspect $shell 2>/dev/null | grep -q ClipboardGet; then how=gnome; fi ;;
esac
if [ -n "$how" ]; then :
elif [ -n "${WAYLAND_DISPLAY:-}" ]; then
  how=wayland
  command -v wl-copy >/dev/null 2>&1 && command -v wl-paste >/dev/null 2>&1 || { say no-wl-clipboard; exit 0; }
elif [ -n "${DISPLAY:-}" ]; then
  how=x11
  command -v xclip >/dev/null 2>&1 || { say no-xclip; exit 0; }
else say no-session; exit 0
fi
[ "@DO@" != state ] || { say ok; exit 0; }
umask 077
d=$(mktemp -d "${TMPDIR:-/tmp}/wjtest-clip.XXXXXX") || { say failed; exit 0; }
trap 'rm -rf "$d"' EXIT
if [ "@DO@" = set ]; then
  base64 -d >"$d/t" <<'WJTEST_TEXT'
@DATA@
WJTEST_TEXT
  # xclip and wl-copy stay behind to answer for the clipboard: not on this connection's output.
  case $how in
    gnome) gdbus call $shell --method org.wjtest.Shell.ClipboardSet "$d/t" 2>/dev/null | grep -q true ;;
    wayland) timeout 10 wl-copy --type text/plain <"$d/t" >/dev/null 2>&1 ;;
    x11) timeout 10 xclip -selection clipboard -in <"$d/t" >/dev/null 2>&1 ;;
  esac && say ok || say failed
  exit 0
fi
# An empty clipboard, or one with no text (a picture), is no text: only no answer is a failure.
: >"$d/t"
case $how in
  gnome) gdbus call $shell --method org.wjtest.Shell.ClipboardGet "$d/t" 2>/dev/null | grep -q true || { say failed; exit 0; } ;;
  wayland) timeout 10 wl-paste --no-newline --type text >"$d/t" 2>/dev/null; [ $? != 124 ] || { say failed; exit 0; } ;;
  x11) timeout 10 xclip -selection clipboard -out -target UTF8_STRING >"$d/t" 2>"$d/e"
       [ $? != 124 ] && ! grep -qi "can't open display" "$d/e" || { say failed; exit 0; } ;;
esac
[ "$(wc -c <"$d/t")" -le @LIMIT@ ] || { say too-big; exit 0; }
say ok
base64 <"$d/t"
'''

MACOS = r'''say() { echo "wjtest-clipboard: $*"; }
pgrep -x Finder >/dev/null 2>&1 || { say no-session; exit 0; }
[ "@DO@" != state ] || { say ok; exit 0; }
umask 077
d=$(mktemp -d /tmp/wjtest-clip.XXXXXX) || { say failed; exit 0; }
trap 'rm -rf "$d"' EXIT
if [ "@DO@" = set ]; then
  base64 -D >"$d/t" <<'WJTEST_TEXT'
@DATA@
WJTEST_TEXT
  @SESSION@ env LC_ALL=en_US.UTF-8 pbcopy <"$d/t" >/dev/null 2>&1 && say ok || say failed
  exit 0
fi
@SESSION@ env LC_ALL=en_US.UTF-8 pbpaste >"$d/t" 2>/dev/null </dev/null || { say failed; exit 0; }
[ "$(wc -c <"$d/t")" -le @LIMIT@ ] || { say too-big; exit 0; }
say ok
base64 <"$d/t"
'''

# Run in the desktop session. The text is in a file beside it, removed as soon as it's read.
WINDOWS = r'''$ErrorActionPreference = 'Stop'
$file = [IO.Path]::ChangeExtension($MyInvocation.MyCommand.Path, '.txt')
try {
  Add-Type -AssemblyName System.Windows.Forms
  if ('@DO@' -eq 'set') {
    $text = [IO.File]::ReadAllText($file, [Text.Encoding]::UTF8)
    [Windows.Forms.Clipboard]::SetDataObject($text, $true, 20, 100)
    Write-Output 'wjtest-clipboard: ok'
  } else {
    $bytes = [Text.Encoding]::UTF8.GetBytes([Windows.Forms.Clipboard]::GetText())
    if ($bytes.Length -gt @LIMIT@) { Write-Output 'wjtest-clipboard: too-big' }
    else {
      Write-Output 'wjtest-clipboard: ok'
      Write-Output ([Convert]::ToBase64String($bytes, 'InsertLineBreaks'))
    }
  }
} catch { Write-Output 'wjtest-clipboard: failed' }
finally { Remove-Item $file -Force -ErrorAction SilentlyContinue }
'''
# What SSH runs, all in one connection (each start of PowerShell takes a second or more).
WINDOWS_SSH = 'powershell -NoProfile -ExecutionPolicy Bypass -Command "iex ([Console]::In.ReadToEnd())"'
WINDOWS_OUTER = r"""$ProgressPreference = 'SilentlyContinue'
$at = 'C:\wjtest\run\@NAME@'
if (-not (Test-Path C:\wjtest\wjtest-desktop.ps1) -or -not (Test-Path C:\wjtest\wjtest-hidden.vbs)) { 'wjtest-clipboard: no-scripts' }
elseif (-not (Get-Process explorer -ErrorAction SilentlyContinue)) { 'wjtest-clipboard: no-session' }
elseif ('@DO@' -eq 'state') { 'wjtest-clipboard: ok' }
else {
  try {
    New-Item -ItemType Directory -Force C:\wjtest\run | Out-Null
    [IO.File]::WriteAllBytes("$at.txt", [Convert]::FromBase64String('@DATA@'))
    [IO.File]::WriteAllBytes("$at.ps1", [Convert]::FromBase64String('@INNER@'))
    Set-Content -Encoding ASCII "$at.cmd" "@powershell -NoProfile -Sta -ExecutionPolicy Bypass -File $at.ps1"
    & C:\wjtest\wjtest-desktop.ps1 run "$at.cmd" 20
  } finally { Remove-Item "$at.*" -Force -ErrorAction SilentlyContinue }
}
"""


def _answer(out: str) -> str:
    """The script's output -> the base64 after its "ok"; ClipboardError for anything else."""
    lines = out.splitlines()
    for n, line in enumerate(lines):
        if line.startswith(MARK):
            word = line[len(MARK):].strip()
            if word != "ok":
                raise ClipboardError(word)
            return "".join(x.strip() for x in lines[n + 1:])
    raise ClipboardError("failed")


def _decode(b64: str) -> str:
    try:
        return base64.b64decode(b64, validate=True).decode("utf-8", "replace").replace("\r\n", "\n")
    except (binascii.Error, ValueError):
        raise ClipboardError("failed") from None


def _run(argv: list[str], script: str | None, env: dict | None = None) -> str:
    try:
        r = subprocess.run(argv, input=script, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise ClipboardError("failed") from None
    return _answer(r.stdout)


def _fill(script: str, do: str, text: str = "", **more: str) -> str:
    data = base64.encodebytes(text.encode("utf-8", "replace")).decode().rstrip("\n")
    for k, v in {"DO": do, "LIMIT": str(LIMIT), "DATA": data, **more}.items():
        script = script.replace(f"@{k}@", v)
    return script


class _Machine:
    """A VM or a physical machine (providers' VM), over SSH."""

    def __init__(self, vm):
        self.vm = vm

    def run(self, do: str, text: str = "") -> str:
        from ..providers.qemu import ssh_env
        vm = self.vm
        if vm.g.windows:
            return self._windows(do, text)
        if vm.g.macos:
            from ..providers.vz import session_python
            script = _fill(MACOS, do, text, SESSION=session_python(vm)[0].strip())
        else:
            script = _fill(LINUX, do, text, ENV="$HOME/.cache/wjtest/session.env")
        return _run(vm.argv("sh -s"), script, ssh_env())

    def _windows(self, do: str, text: str) -> str:
        from ..providers.qemu import ssh_env
        inner = base64.b64encode(_fill(WINDOWS, do).encode()).decode()
        script = _fill(WINDOWS_OUTER, do, text.replace("\r\n", "\n").replace("\n", "\r\n"),
                       NAME=f"clip-{secrets.token_hex(6)}", INNER=inner)
        return _run(self.vm.argv(WINDOWS_SSH), script, ssh_env())


class _Container:
    def __init__(self, engine: str, name: str):
        self.engine, self.name = engine, name

    def run(self, do: str, text: str = "") -> str:
        return _run([self.engine, "exec", "-i", self.name, "sh", "-s"], _fill(LINUX, do, text, ENV="/tmp/session.env"))


def machine(vm) -> _Machine:
    return _Machine(vm)


def container(engine: str, name: str) -> _Container:
    return _Container(engine, name)


def state(on) -> dict:
    """{ok, why, missing}: whether its clipboard can be used now; missing: for want of what the
    wjtest tools install."""
    try:
        on.run("state")
    except ClipboardError as e:
        return {"ok": False, "why": str(e), "missing": e.word in MISSING}
    return {"ok": True, "why": "", "missing": False}


def put(on, text: str) -> None:
    on.run("set", text)


def get(on) -> str:
    return _decode(on.run("get"))
