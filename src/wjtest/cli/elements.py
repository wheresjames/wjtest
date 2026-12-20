"""wjtest elements: what's on a VM's or container's screen as its accessibility tree sees it
(buttons, fields, menus, labels, each with where it is), and wjtest find: where some text is.

An agent clicks "Save" by its place in this list instead of guessing it from a picture. Read in
the desktop's session, as `wjtest windows` is (winlist.py), nothing installed:
- Linux: AT-SPI over D-Bus (Gio, as the GNOME and KWin drivers use it). GTK apps take part on
  their own; a Qt app with QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1, Chromium and Electron with
  --force-renderer-accessibility. On Wayland an element's place is its window's, not the screen's.
- Windows: UI Automation, from PowerShell in the desktop session.
- macOS: the Accessibility API (AXUIElement), with the Accessibility permission wjtest's setup gives.

Places are pixels of the picture `wjtest shot` takes (x, y: the top left; cx, cy: the middle).
`wjtest find` looks through the elements' names and text first, then, with tesseract on this
computer, at the picture itself (OCR).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import config, ui
from . import winlist
from .. import util

MARK = "wjtest-elements:"
MAX = 400                 # elements at most (--max)

# Run in the guest's desktop session (winlist.script puts FILES, DRIVER, MARK and ARGS before it).
GUEST = r'''
import base64, json, os, shutil, sys, tempfile
LIMIT, WINDOW, DEPTH = int(ARGS.get("max") or 400), (ARGS.get("window") or "").lower(), 40
out, note = [], ""

def add(role, name, rect, states, app, window, depth, text=""):
    e = {"role": role, "name": name, "app": app, "window": window, "depth": depth, "states": states}
    if rect and rect[2] > 0 and rect[3] > 0:
        e.update(x=int(rect[0]), y=int(rect[1]), width=int(rect[2]), height=int(rect[3]),
                 cx=int(rect[0] + rect[2] // 2), cy=int(rect[1] + rect[3] // 2))
    if text:
        e["text"] = text[:200]
    out.append(e)

# Roles worth listing even without a name (an agent types into a field it can't name).
PLAIN = {"text", "entry", "password text", "combo box", "check box", "radio button", "push button", "toggle button",
         "spin button", "slider", "menu item", "page tab", "list item", "table cell", "tree item", "link",
         "AXTextField", "AXTextArea", "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem",
         "AXComboBox", "AXSlider", "AXLink", "AXCell", "AXRow", "AXTab"}

kind = DRIVER or os.environ.get("WJTEST_DRIVER", "")
if kind == "macos":
    d = tempfile.mkdtemp(prefix="wjtest-el-")
    for name, data in FILES.items():
        p = os.path.join(d, *name.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(base64.b64decode(data))
    sys.path.insert(0, d)
    sys.dont_write_bytecode = True
    import ctypes
    from drivers import macos as M
    m = M.MacDriver()
    def val(el, attr):
        v = M._attr(el, attr)
        if not v:
            return ""
        try:
            return M.py_str(v)
        except Exception:
            return ""
    def rect(el):
        p, s = M._attr(el, "AXPosition"), M._attr(el, "AXSize")
        if not p or not s:
            return None
        pt, sz = M.CGPoint(), M.CGSize()
        if not (M.ax.AXValueGetValue(p, M.kAXValueCGPointType, ctypes.byref(pt))
                and M.ax.AXValueGetValue(s, M.kAXValueCGSizeType, ctypes.byref(sz))):
            return None
        k = m.scale
        return (pt.x * k, pt.y * k, sz.width * k, sz.height * k)
    def walk(el, app, window, depth):
        if len(out) >= LIMIT or depth > DEPTH:
            return
        role = val(el, "AXRole")
        name = val(el, "AXTitle") or val(el, "AXDescription") or val(el, "AXLabel")
        text = val(el, "AXValue") if role in ("AXTextField", "AXTextArea", "AXStaticText") else ""
        if role == "AXStaticText" and not name:
            name, text = text, ""
        if name or role in PLAIN:
            st = [s for s, a in (("focused", "AXFocused"), ("enabled", "AXEnabled"), ("selected", "AXSelected")) if M._attr(el, a) == M.kCFBooleanTrue]
            add(role, name, rect(el), st, app, window, depth, text)
        kids = M._attr(el, "AXChildren")
        for i in range(M.cf.CFArrayGetCount(kids) if kids else 0):
            walk(M.cf.CFArrayGetValueAtIndex(kids, i), app, window, depth + 1)
    if not M.ax.AXIsProcessTrusted():
        note = "no Accessibility permission for python3 here: wjtest's setup gives it (System Settings › Privacy & Security › Accessibility)"
    for w in m._windows():
        if WINDOW and WINDOW not in (w["title"] or "").lower():
            continue
        el = m._ax_window(w["id"])
        if el:
            walk(el, w["owner"], w["title"], 0)
    shutil.rmtree(d, ignore_errors=True)
else:
    from gi.repository import Gio, GLib
    STATES = {1: "active", 4: "checked", 7: "editable", 8: "enabled", 10: "expanded", 12: "focused", 20: "pressed",
              23: "selected", 25: "showing", 30: "visible"}
    sess = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    try:
        addr = sess.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
                              GLib.VariantType("(s)"), 0, 5000, None).unpack()[0]
        bus = Gio.DBusConnection.new_for_address_sync(
            addr, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    except Exception as e:
        print(MARK + json.dumps({"desktop": kind, "elements": [], "note": f"no accessibility bus in this session ({e}): at-spi2-core"}))
        sys.exit(0)
    def call(n, p, iface, method, args, sig):
        return bus.call_sync(n, p, iface, method, args, GLib.VariantType(sig), 0, 3000, None).unpack()
    def prop(n, p, iface, name):
        return call(n, p, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (iface, name)), "(v)")[0]
    def states(n, p):
        bits = call(n, p, "org.a11y.atspi.Accessible", "GetState", None, "(au)")[0]
        on = {i * 32 + b for i, word in enumerate(bits) for b in range(32) if word >> b & 1}
        return on
    def walk(n, p, app, window, depth):
        if len(out) >= LIMIT or depth > DEPTH:
            return
        try:
            role = call(n, p, "org.a11y.atspi.Accessible", "GetRoleName", None, "(s)")[0]
            name = prop(n, p, "org.a11y.atspi.Accessible", "Name") or ""
            on = states(n, p)
        except Exception:
            return                                   # gone meanwhile
        if depth > 0 and 25 not in on:
            return                                   # not showing: nor is what's in it
        if role in ("frame", "window", "dialog") and depth <= 1:
            window = name
            if WINDOW and WINDOW not in name.lower():
                return
        rect, text = None, ""
        if name or role in PLAIN:
            try:
                rect = call(n, p, "org.a11y.atspi.Component", "GetExtents", GLib.Variant("(u)", (0,)), "((iiii))")[0]
            except Exception:
                pass
            if role in ("text", "entry", "password text", "paragraph", "label") and role != "password text":
                try:
                    text = call(n, p, "org.a11y.atspi.Text", "GetText", GLib.Variant("(ii)", (0, 200)), "(s)")[0]
                except Exception:
                    pass
            if role != "application" and depth > 0:
                add(role, name, rect, sorted(STATES[s] for s in on if s in STATES and s not in (25, 30)), app, window, depth, text if text != name else "")
        try:
            kids = call(n, p, "org.a11y.atspi.Accessible", "GetChildren", None, "(a(so))")[0]
        except Exception:
            kids = []
        for kn, kp in kids:
            walk(kn, kp, app, window, depth + 1)
    try:
        apps = call("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root", "org.a11y.atspi.Accessible", "GetChildren", None, "(a(so))")[0]
    except Exception as e:
        apps = []
        note = f"the accessibility registry didn't answer ({e})"
    for n, p in apps:
        try:
            app = prop(n, p, "org.a11y.atspi.Accessible", "Name") or n
        except Exception:
            continue
        walk(n, p, app, "", 0)
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        note = (note + "; " if note else "") + "Wayland: places are within each window, not the screen's"
    if not out and not note:
        note = ("no app here takes part in accessibility: GTK apps do; Qt apps with QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1, "
                "Chromium and Electron with --force-renderer-accessibility")
print(MARK + json.dumps({"desktop": kind, "elements": out, "note": note, "truncated": len(out) >= LIMIT}), flush=True)
'''

# Windows: UI Automation in the desktop session (PowerShell; no Python module needed).
WINDOWS_PS = r'''
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$limit = [int]$env:WJ_MAX; $want = $env:WJ_WINDOW; $out = New-Object System.Collections.ArrayList
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$plain = @("Edit","ComboBox","CheckBox","RadioButton","Button","MenuItem","TabItem","ListItem","TreeItem","Hyperlink","Slider","DataItem","Spinner")
function Walk($el, $app, $win, $depth) {
  if ($out.Count -ge $limit -or $depth -gt 40) { return }
  try { $c = $el.Current } catch { return }
  if ($c.IsOffscreen -and $depth -gt 0) { return }
  $role = $c.ControlType.ProgrammaticName -replace '^ControlType\.', ''
  if ($c.Name -or $plain -contains $role) {
    $r = $c.BoundingRectangle; $st = @()
    if ($c.HasKeyboardFocus) { $st += "focused" }; if ($c.IsEnabled) { $st += "enabled" }
    $e = [ordered]@{ role = $role; name = $c.Name; app = $app; window = $win; depth = $depth; states = $st }
    if (-not $r.IsEmpty -and $r.Width -gt 0) {
      $e.x = [int]$r.X; $e.y = [int]$r.Y; $e.width = [int]$r.Width; $e.height = [int]$r.Height
      $e.cx = [int]($r.X + $r.Width / 2); $e.cy = [int]($r.Y + $r.Height / 2)
    }
    if ($role -eq "Edit") { try { $e.text = ($el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)).Current.Value } catch {} }
    [void]$out.Add($e)
  }
  $k = $walker.GetFirstChild($el)
  while ($k -ne $null) { Walk $k $app $win ($depth + 1); $k = $walker.GetNextSibling($k) }
}
$top = $walker.GetFirstChild($A::RootElement)
while ($top -ne $null) {
  $t = $top.Current
  if ($t.Name -and (-not $want -or $t.Name.ToLower().Contains($want.ToLower()))) {
    $app = ""; try { $app = (Get-Process -Id $t.ProcessId).ProcessName } catch {}
    Walk $top $app $t.Name 0
  }
  $top = $walker.GetNextSibling($top)
}
"MARK" + (@{ desktop = "win32"; elements = $out; note = ""; truncated = ($out.Count -ge $limit) } | ConvertTo-Json -Depth 4 -Compress)
'''


def of_windows_vm(vm, ref: str, window: str, limit: int) -> dict:
    """UI Automation in a Windows VM's desktop session, as `windows` lists its windows there."""
    from ..providers.windows import WIN_PS
    ssh = winlist.vm_ssh(vm, ref, 150)
    with tempfile.TemporaryDirectory() as tmp:
        ps = WINDOWS_PS.replace('"MARK"', json.dumps(MARK))
        (Path(tmp) / "elements.ps1").write_text(ps, encoding="utf-8-sig")
        (Path(tmp) / "elements.cmd").write_bytes(
            (f"@set WJ_MAX={limit}\r\n@set WJ_WINDOW={window}\r\n"
             "@powershell -NoProfile -ExecutionPolicy Bypass -File C:\\wjtest\\run\\elements.ps1 > C:\\wjtest\\run\\elements.txt 2>&1\r\n").encode())
        ssh("New-Item -ItemType Directory -Force C:\\wjtest\\run | Out-Null")
        if not vm.scp(str(Path(tmp) / "elements.ps1"), str(Path(tmp) / "elements.cmd"), "tester@127.0.0.1:C:/wjtest/run/"):
            ui.die(f"could not reach {ref}")
    ssh(f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\elements.cmd 120")
    r = ssh("Get-Content -Encoding UTF8 C:\\wjtest\\run\\elements.txt")
    return winlist.answer(r.stdout, r.stderr, ref, MARK, "read {ref}'s elements")


def elements(ref: str, layout: config.Layout, window: str = "", limit: int = MAX) -> dict:
    """{"desktop", "elements": [{role, name, app, window, depth, states, x, y, width, height, cx, cy, text?}],
    "note", "truncated"}"""
    args = {"window": window, "max": limit}
    from . import devicecmds
    if devicecmds.at(ref, layout):
        d = devicecmds.elements(ref, layout)
        d["truncated"] = len(d["elements"]) > limit
        d["elements"] = d["elements"][:limit]
        return d
    if ref.startswith("container:"):
        r = winlist.in_container(ref.removeprefix("container:"), winlist.script("", GUEST, MARK, args), timeout=120)
        return winlist.answer(r.stdout, r.stderr, ref, MARK, "read {ref}'s elements")
    from . import guestcmds
    vm = guestcmds.running_vm(ref, layout)
    if vm.g.windows:
        return of_windows_vm(vm, ref, window, limit)
    r = winlist.in_vm_session(vm, ref, GUEST, MARK, args, timeout=150)
    return winlist.answer(r.stdout, r.stderr, ref, MARK, "read {ref}'s elements")


def line(e: dict) -> str:
    where = f"{e['cx']},{e['cy']}" if "cx" in e else "-"
    st = f" [{', '.join(s for s in e.get('states') or [] if s != 'enabled')}]" if set(e.get("states") or []) - {"enabled"} else ""
    text = f" = {e['text']!r}" if e.get("text") else ""
    return f"{where:<11} {'  ' * min(e.get('depth', 0), 8)}{e['role']}: {e['name'] or '-'}{text}{st}"


# ---- finding text -------------------------------------------------------------------------------------

def matches(els: list[dict], text: str, role: str = "") -> list[dict]:
    """Elements whose name (or text) has this in it, exact ones first, then by size (smallest:
    the button, not the panel it's on)."""
    t = text.lower()
    hits = [e for e in els if "cx" in e and (t in (e.get("name") or "").lower() or t in (e.get("text") or "").lower())
            and (not role or role.lower() in e["role"].lower())]
    return sorted(hits, key=lambda e: ((e.get("name") or "").lower() != t, e["width"] * e["height"]))


def ocr(png: bytes, text: str) -> list[dict]:
    """Where `text` is in a picture, by tesseract (on this computer): [{text, x, y, width, height, cx, cy, by: ocr}]."""
    exe = shutil.which("tesseract")
    if not exe:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "s.png"
        f.write_bytes(png)
        r = subprocess.run([exe, str(f), "stdout", "tsv"], capture_output=True, text=True, timeout=120)
    words = []
    for ln in r.stdout.splitlines()[1:]:
        c = ln.split("\t")
        if len(c) == 12 and c[11].strip() and c[0] == "5":
            words.append({"text": c[11].strip(), "block": (c[2], c[3], c[4]), "x": int(c[6]), "y": int(c[7]),
                          "width": int(c[8]), "height": int(c[9])})
    want = text.lower().split()
    out = []
    # A phrase: consecutive words of one line that read as it.
    for i in range(len(words)):
        run = words[i:i + len(want)]
        if len(run) == len(want) and all(r["block"] == run[0]["block"] for r in run) \
                and all(w in r["text"].lower() for w, r in zip(want, run, strict=True)):
            x0, y0 = min(r["x"] for r in run), min(r["y"] for r in run)
            x1, y1 = max(r["x"] + r["width"] for r in run), max(r["y"] + r["height"] for r in run)
            out.append({"text": " ".join(r["text"] for r in run), "x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0,
                        "cx": (x0 + x1) // 2, "cy": (y0 + y1) // 2, "by": "ocr"})
    return out


def find(ref: str, text: str, layout: config.Layout, role: str = "", window: str = "", use_ocr: bool = True) -> dict:
    """Where `text` is on a screen: {"found": [...], "by": elements | ocr | none, "note"}."""
    note = ""
    try:
        d = elements(ref, layout, window)
        hits = [{**e, "by": "elements"} for e in matches(d["elements"], text, role)]
        note = d.get("note") or ""
    except ui.Fatal as e:
        hits, note = [], str(e)
    if hits:
        return {"found": hits[:20], "by": "elements", "note": note}
    if use_ocr and not role:
        if not shutil.which("tesseract"):
            return {"found": [], "by": "none", "note": (note + "; " if note else "") + "no tesseract here to read the screen "
                    "itself (sudo apt install tesseract-ocr)"}
        from ..client import Client
        from . import screencmds
        c = Client(layout).ensure()
        with tempfile.TemporaryDirectory() as tmp:
            f = screencmds.take(c, screencmds.where(ref, layout), ref, str(Path(tmp) / "s.png"))
            hits = ocr(f.read_bytes(), text)
        return {"found": hits[:20], "by": "ocr" if hits else "none", "note": note}
    return {"found": [], "by": "none", "note": note}


# ---- the commands ------------------------------------------------------------------------------------

def command(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest elements", description="What's on a VM's or container's screen, as its "
                                "accessibility tree sees it: each element's role, name and place (pixels of `wjtest shot`'s picture).")
    p.add_argument("ref", help="a VM (<machine>/<name>), or container:<name>")
    p.add_argument("--window", metavar="TITLE", help="only the window with this in its title")
    p.add_argument("--max", type=int, default=MAX, help=f"elements at most (default {MAX})")
    a = p.parse_args(argv)
    d = elements(a.ref, layout, a.window or "", max(1, min(a.max, 5000)))
    ui.emit({"ref": a.ref, **d})
    for e in d["elements"]:
        print(line(e))
    if d.get("note"):
        ui.warn(d["note"])
    if d.get("truncated"):
        ui.warn(f"more than {a.max}: --window TITLE, or --max N")
    return 0


def find_command(argv: list[str], layout: config.Layout) -> int:
    p = util.Parser(prog="wjtest find", description="Where some text is on a VM's or container's screen: "
                                "an element with it in its name first, else (with tesseract here) read off the picture.")
    p.add_argument("ref", help="a VM (<machine>/<name>), or container:<name>")
    p.add_argument("text")
    p.add_argument("--role", help="only elements of this role (button, push button, menu item, Edit ...)")
    p.add_argument("--window", metavar="TITLE", help="only in the window with this in its title")
    p.add_argument("--no-ocr", action="store_true", help="only the accessibility tree, never the picture")
    a = p.parse_args(argv)
    d = find(a.ref, a.text, layout, a.role or "", a.window or "", not a.no_ocr)
    ui.emit({"ref": a.ref, "text": a.text, **d})
    for e in d["found"]:
        print(f"{e['cx']},{e['cy']}  {e.get('role', 'text')}: {e.get('name') or e.get('text')}  ({e['by']})")
    if not d["found"]:
        ui.die(f"no {a.text!r} on its screen" + (f" ({d['note']})" if d.get("note") else ""), code=ui.ERROR)
    return 0
