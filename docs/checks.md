# Writing checks

A project's checks are a Python program, `run.py`, that runs inside the target's desktop
session: in a VM, in a container, or on a real computer. wjtest copies it in, starts it with
a few standard arguments, and copies back what it writes. What the checks test is up to the project.
wjtest provides the tools that every desktop-application test needs and that are hard to get
right on each desktop: finding windows, focusing, moving and resizing them, taking
screenshots, comparing images, and reporting progress.

## The contract

```
  the project                          the target's desktop session
  ────────────                         ────────────────────────────
  tests/desktop/   ──┐
    run.py           │  check bundle   /checks (or ~/.cache/wjtest/checks)
    ...              ├───────────────►   run.py, the project's files
  wjtest's agent   ──┘                   image.py, drivers/, report.py, ...
                                               │
                                               │ python3 run.py --driver … --out <dir>
                                               ▼
  .wjtest/runs/<run>/<target>/  ◄───────  <dir>: results.json, shots/, report.d/
    + shots/screen.png (from outside)          exit status 0 = passed
    + network.json
    + the report
```

`[checks] dir` in `wjtest.toml` names a directory with `run.py` at its top. wjtest runs it
like this:

```sh
python3 run.py --driver x11 --target debian-13-xfce --out <dir> [project args] [--only C1,C4]
```

| Argument | Meaning |
|---|---|
| `--driver` | Which window-system driver to use: `x11`, `kwin`, `gnome`, `labwc`, `win32` or `macos`. In containers it isn't passed: the image sets `WJTEST_DRIVER`, so default `--driver` to `os.environ.get("WJTEST_DRIVER", "x11")`. |
| `--target` | The machine's or container target's name, for the report. |
| `--out` | A directory to write results into. Everything in it comes back to `.wjtest/runs/<run>/<target>/`. |
| project args | From `[check.<os>] args`: `linux`, `windows`, `macos` (VMs and real computers) or `container`. |
| `--only` | Only when `--only` is passed to `wjtest test` or `check`: a comma-separated list of check ids. |

What `run.py` should do:

- **Exit 0** when everything passed and non-zero otherwise. `wjtest check` exits with the same
  status, and the run is recorded as done or failed.
- **Write `results.json`** into `--out`, in [wjtest's results format](reports.md#the-results-format).
  wjtest makes [the report](reports.md) from it: the checks become its Checks section, with the
  network, screenshots, environment and output around them. The agent's `report.py` writes it
  automatically (see [Results](#results)). On a VM or a real computer, a run that leaves no
  `results.json` fails: the report gets a single ERROR check, `run.py`, saying how it ended,
  with the last lines of its output (all of it is kept as `logs/checks.log`). In a container, a
  runner that writes only its own `report.md` still works: the report shows it as a section.
- **More sections**, optionally: Markdown files in `--out/report.d/`.
- Put screenshots under `--out/shots/`. After `wjtest check`, wjtest adds
  `shots/screen.png` itself: the whole screen when the checks ended (taken from outside a VM
  through QEMU, or from inside the session on a real computer).

The checks run as the test user (`tester` in VMs and containers, the configured account on a
real computer) with the session's environment, so windows, focus and the clipboard work as
they do for a person sitting there. They have no terminal.

Use only Python's standard library: the target has a plain `python3` (3.8 or newer) and
nothing else that can be relied on. wjtest's agent is standard library only too. On Linux, the
drivers also use command-line tools that wjtest's setup installs (`xdotool`, `xprop`,
`xwininfo`, `wmctrl`, ImageMagick's `import`; `ydotool` on KDE Wayland; Python's GObject
bindings on GNOME and KDE Wayland; `grim` on labwc).

## The guest agent

wjtest puts these files next to `run.py` in the check bundle, so they are imported
directly:

```python
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from image import Image, Rect, diff, changed_fraction
from progress import report
```

### Drivers

Load the one for the given session (`--driver`):

```python
import drivers
d = drivers.get(args.driver)     # no name: WJTEST_DRIVER, else x11; an unknown one: ValueError
```

`drivers.NAMES` lists them. Keyword arguments go to the driver's constructor.

| Driver | Session | How it works |
|---|---|---|
| `x11` | Any X11 desktop | `xdotool`, `xprop`, `xwininfo`, `wmctrl`, ImageMagick |
| `kwin` | KDE Plasma on Wayland | KWin's scripting interface over D-Bus, `ydotool` for the pointer |
| `gnome` | GNOME on Wayland | wjtest's GNOME Shell extension, over D-Bus |
| `labwc` | labwc on Wayland (Raspberry Pi OS's desktop; other wlroots compositors too) | wlroots' window-list and virtual-pointer protocols, spoken directly; `grim` for screenshots |
| `win32` | Windows | the Win32 API through `ctypes` |
| `macos` | macOS | Quartz and the Accessibility API through `ctypes` (needs Screen Recording and Accessibility permission) |

Every driver has the same methods. Windows are identified by an integer id.

| Method | Returns / does |
|---|---|
| `describe()` | A line about the session: "X11, window manager: xfwm4". |
| `find_window(title)` | The id of the visible window whose title is exactly `title`, or 0. |
| `active_window()` | The focused window's id. |
| `activate(wid)` | Focus and raise it. |
| `title(wid)`, `app(wid)` | Its title; the application it belongs to. |
| `client_rect(wid)` | Its content area, as a `Rect` in screen pixels. |
| `title_bar(wid)` | Its title bar's `Rect`. |
| `move(wid, x, y)`, `resize(wid, w, h)` | Move its frame's top-left corner to (x, y), or size the whole window (frame included) to w × h, through the window manager. |
| `states(wid)` | A set of state names (`FULLSCREEN`, `MAXIMIZED_VERT`, `HIDDEN`, ...). |
| `set_fullscreen(wid, on)` | Turn fullscreen on or off. |
| `set_maximized(wid, on)` | Maximize it, or restore it. On macOS, which has no maximized state, it fills the screen less the menu bar and Dock (as Window › Fill does), and `off` puts it back. `states` then has `MAXIMIZED_VERT` and `MAXIMIZED_HORZ`. |
| `click(x, y, button="left")` | A click at (x, y): a dialog's button or checkbox, as the user would; `button="right"` for a context menu, `"middle"`. |
| `drag(x, y, dx, dy)` | Press the left button at (x, y), move by (dx, dy), release: a real pointer drag. On X11 it returns half a second after the release, once the window manager has finished the move or resize it started. |
| `park_pointer()` | Move the pointer out of the way (before screenshots). |
| `screenshot(region=None)` | An `Image` of the screen, or of a `Rect` of it. |

**labwc keeps window geometry to itself.** It tells no client where a window is or how big,
and offers no way to move or resize one. So the `labwc` driver's `frame_rect`, `client_rect`,
`title_bar`, `move` and `resize` raise `Skip` with that reason, and a check that needs them ends
as skipped, not failed. The driver's `geometry` is `False`, so a check can do without
(`getattr(d, "geometry", True)`): fullscreen, for example, can be checked by `states()` and
the screen. Everything else works: the window list, focus, fullscreen on and off, `drag`
(real pointer input), screenshots. It also has `close(wid)`.

The X11, KWin and GNOME drivers also have `clients()` (every managed window's id) and
`frame_extents(wid)`. The X11, Windows and macOS drivers have `frame_rect(wid)` (the whole
window, frame included). The X11 driver has `size_step(wid)`: the steps a window resizes in
(a terminal's character cell, from its size hints), so a resize lands within one step of what
was asked.

### The application

`[check.<os>] app` ([projects](projects.md#checkos)) is running when the checks start. A
check that needs it fresh, or stopped, uses the `app` module:

```python
import app
app.running()            # True while it runs: the process wjtest started, else one of its name
app.restart(fresh=True)  # stopped, then started again with a new log
app.stop(); app.start()
app.log()                # where its output goes: WJTEST_APP_LOG
```

It starts the app as wjtest does (on Windows, through the same scheduled task, in the desktop
session; on macOS, in the session through `launchctl asuser`), so a check that restarts it leaves it as wjtest would. `python3 app.py
start|stop|restart|ensure|status` does the same from a shell. `WJTEST_DEPLOY` is the deploy's
command, for a check that builds or installs again on purpose.

### Processes

`proc` measures processes, on Linux (`/proc`), Windows and macOS (`ps`, `lsof`):

| Function | Returns |
|---|---|
| `pids(program)` | This user's processes of that program, by name |
| `alive(pid)`, `name(pid)`, `args(pid)`, `parent(pid)` | About one process |
| `cpu_seconds(pid)`, `rss_mb(pid)`, `cpu_share(pid, seconds)` | Its CPU time, memory, and share of a CPU over a while |
| `compositor_pid()` | The desktop's compositor (kwin, gnome-shell, mutter, ...; macOS: WindowServer), 0 if none is known |
| `sockets(pids)` | Their sockets: `(proto, local, remote, listening)` |
| `network_use(sock)`, `describe(sock)` | Whether a socket reaches beyond this machine (or listens for it); a line about it |

`proc.SocketWatch(programs, interval)` is a thread sampling their sockets (every 0.25 s on Linux,
every second on Windows and macOS) while the checks run:
`stop()` it, then look at its `seen` (sockets using the network) and `samples`.

### Test windows

Other programs' windows with known titles, for checks of how the application treats them:

```python
import testwindows
wins = testwindows.open(d, [
    {"kind": "xterm", "title": "TB xterm", "rect": (120, 140, 900, 420)},
    {"kind": "gtk3", "title": "TB GTK3"},
    {"kind": "qt", "title": "TB Qt", "text": "a Qt window"},
])
try:
    for w in wins:
        assert w.wid, w.error        # w.title: as shown (Notepad adds " - Notepad")
    ...
finally:
    testwindows.close(wins)
```

Kinds: `xterm`, `gtk3` (`python3-gi`), `qt` (`python3-pyqt6`, or PySide6) on Linux; `notepad`, `cmd`,
`winforms` on Windows. Each is placed at its `rect` (x, y, width, height) through the driver.
Their titles and `text` (default: "<title>: a test window") are all the text they show, so
screenshots that may go into a product's documentation can give them ordinary ones ("Notes",
"Report.txt").
The toolkits must be installed (`[prepare.linux] packages`). On GNOME on Wayland the GTK and Qt
windows run on X11, where GNOME draws their title bars; `WJTEST_TEST_ENV` (`NAME=value ...`)
sets the toolkits' environment instead. On Windows the checks run elevated, but the test windows
open at the session's own level, as the application runs: an application can't reach an
elevated program's windows.

### Images

`image.py` handles screenshots as plain RGB buffers, with no image library needed.

| | |
|---|---|
| `Rect(x, y, w, h)` | A rectangle. `offset(dx, dy)`, `intersect(other)`, `area`. |
| `Image(width, height, data)` | 8-bit RGB, rows top to bottom. `Image.from_png(bytes)`, `Image.from_ppm(bytes)`. |
| `img.crop(rect)` | A part of it (clipped at the edges). |
| `img.scaled(factor)` | A smaller (or larger) copy. |
| `img.png()`, `img.save_png(path)` | Encode it. |
| `img.mean()`, `img.stddev()` | Brightness statistics: a blank or black region has a low standard deviation. |
| `diff(a, b)` | The mean absolute difference per channel (0 to 255) of two images of the same size. |
| `changed_fraction(a, b, threshold=24)` | The share of pixels that changed by more than `threshold`. |
| `changed_cells(a, b, cell=16)` | The squares of `cell` pixels where two same-sized images differ at all. |
| `regions(cells, cell, width, height)` | Touching changed cells joined into `Rect`s, largest first: *where* a picture changed. |
| `marked(img, rects)` | A copy with each `Rect` outlined in red, for a report. |

A typical check: screenshot a window's title bar, move the window, screenshot again at the
new place, and compare.

```python
wid = d.find_window("My App")
d.activate(wid)
bar = d.title_bar(wid)
before = d.screenshot(bar)
d.move(wid, bar.x + 100, bar.y + 50)
after = d.screenshot(d.title_bar(wid))
ok = diff(before, after) < 10        # the same title bar, somewhere else
```

And to show *where* something changed:

```python
cells = changed_cells(before_screen, after_screen)
boxes = regions(cells, 16, after_screen.width, after_screen.height)
c.shot("What changed", marked(after_screen, boxes))
```

### Progress

Tell the UI how far the checks are. It shows on the machine's row and page:

```
  debian-13-xfce/l-1a2b3c   ████████░░░░░░░░░░░░  40%  C3: playback
```

```python
from progress import report
report(30, "C3: playback")           # a percentage (0-100) and a status line
report(None, "waiting for the app")  # under way, no percentage
report()                             # clear it
```

In a VM it posts to `http://10.0.2.100/`, which QEMU forwards to wjtestd as that VM's
progress: no login and no setup needed in the guest. In a container it writes a file that
`wjtest test` passes on. Where there is no endpoint (a macOS VM, a real computer) it quietly
does nothing after the first attempt. `WJTEST_PROGRESS_URL` overrides the address, and an
empty value turns it off.

Progress can also be sent from anything else in a QEMU VM, in any language:

```sh
curl -d '40 building' http://10.0.2.100/
```

```powershell
Invoke-RestMethod -Method Post -Uri http://10.0.2.100/ -Body '40 building'
```

And from a script on the host, against any instance:

```sh
wjtest progress debian-13-xfce/l-1a2b3c 40 "building"
wjtest progress debian-13-xfce/l-1a2b3c --clear
```

Progress from a script or a guest ends 5 minutes after its last update. While `deploy` and
`check` hold an instance, they report their own steps too ("deploy: copying the source",
"check: running the checks").

### Results

The agent's `report.py` keeps the results and writes `results.json` in wjtest's format:

```python
from report import Results, Skip
r = Results(args.out, info={"app": version}, total=len(selected), driver=d)
for cid in selected:
    with r.check(cid, CHECKS[cid]) as c:     # timed; an exception makes it ERROR, with its trace
        c.expect(ok, "the window opened")    # ✓ or ✗; a ✗ makes it FAIL
        c.note("took 40 ms")
        c.shot("Title bar", image)           # an Image, PNG bytes or a file: saved in shots/
        if not wanted:
            raise Skip("off by default")
r.write()
sys.exit(r.exit_code())
```

With `total`, each check's start goes to the UI's progress, and `write()` reports the end.
`c.file(label, path)` adds evidence that isn't an image (a log, a dump), linked from the report.

With `driver` (the session's, from `drivers.get()`), a check that fails or errors gets two more
notes: which window had the focus when it ended, and which windows appeared while it ran (where
the driver lists windows: not yet on Windows or macOS). A system dialog that took the focus
mid-check is then named in the report, rather than guessed at from a flaky result.

In a VM, `Results` also records **each check's own network use**: it marks the VM's network at
each check's start and end, and `write()` asks for every check's share in one request and puts
it in the check's `network` in `results.json`. The report then shows it under each check, and
its Network section has a **By check** table. Elsewhere (a container, a real computer) it costs
one 3-second try at the start and nothing after. `Results(..., network=False)` turns it off.

The packets are divided between checks exactly, as of each mark. The processes behind them are
too, to within a few milliseconds on Linux; Windows reports each event with its own time,
which wjtest corrects for the guest's clock. A UDP flow's process is reported once every ten
seconds, so a check that only carries on an earlier check's UDP traffic is credited to the
process seen before it.

### Network

What the VM's (or container's) network did while the checks ran, as wjtest watches it from
outside (the VM page's [Network tab](vms.md#the-network-tab)):

```python
from net import watch, markdown
w = watch()                     # starts watching if needed and marks now; None on a real computer
... the checks ...
activity = w.since() if w else None   # only what happened after the mark
print(markdown(activity))       # a Markdown summary, e.g. for report.d/network.md
```

In Linux guests with `bpftrace`, in Windows guests and in containers, each destination (and,
except in containers, each lookup) also lists the processes behind it, and two helpers judge
the application on its own:

```python
from net import traced, involving
if traced(activity):
    used = involving(activity, ["myapp"])   # its connections and lookups, its children's too
```

`[network]` in `wjtest.toml` ([projects](projects.md#network)) does the same judging on every
`wjtest check`, without code.

A runner with its own loop can do the same as `Results`: `w.mark()` at each check's start and
end, then `w.ranges([(start, end), ...])` once, and `compact(activity)` for each check's
`network` in `results.json`.

`destinations(activity)` and `lookups(activity)` leave out the system's own traffic (each item's
`system`), and `markdown()` lists it last.

`since()` returns each destination (address, the name the guest looked up for it, port,
protocol, packets and bytes each way, and `answered`, `no answer` or `refused`) and the DNS
lookups. It covers the whole VM, so the system's own traffic is in it too. To judge the
application on its own, look at its sockets in the guest as well. A check can do both.
Nothing needs installing in the guest, and on a machine whose network is blocked it still
shows what the guest sent.

`wjtest check` keeps the same record regardless of what the checks do: `network.json` beside the
results, covering the whole check run. It's the report's Network section, and `wjtest test`
sums it up in the summary's Network column. Containers are watched the same way (see
[Containers](containers.md#network)).

## An example to start from

wjtest checks its own guest side with a `run.py` to copy: `tests/guest/run.py` in
wjtest's repository. It is a complete runner:

- argument parsing, including `--only`;
- each check through the agent's `Results` (see [Results](#results)): `expect(ok, text)`,
  `skip(why)`, screenshots as evidence, exceptions caught as `ERROR`, progress reported;
- `results.json` at the end, from which wjtest makes [the report](reports.md).

Its checks exercise the agent itself (G1 to G12: images, windows opening, screenshots, focus,
move and resize, dragging by the title bar, fullscreen, progress, a music player, maximize and
restore, a click focusing a window, right and middle clicks), so they show each driver call in use.

## Running checks

```
                        wjtest test --all
                               │
            ┌──────────────────┴───────────────────┐
     containers, side by side              machines, one after another
     ┌──────┐ ┌──────┐ ┌──────┐            lease ► deploy ► check ► release
     │ xfce │ │ kde  │ │gnome │            lease ► deploy ► check ► release
     └──────┘ └──────┘ └──────┘                         …
            └──────────────────┬───────────────────┘
                     one run, one report
```

| Where | Command |
|---|---|
| Every target of `[targets]`: containers side by side, then each machine on a fresh lease | `wjtest test --all [--only C1,C4] [--keep-failed]` |
| The ones picked from `[targets]`'s list | `wjtest test` |
| Only the containers, or only the machines | `wjtest test --containers [--watch]`, `wjtest test --vms` |
| Some targets | `wjtest test <target>...` (`docker:<name>`, `vm:<name>` where a name is both) |
| A running VM or real computer held | `wjtest check <ref> [--only C1,C4]` (after `wjtest deploy <ref>`) |
| A flaky check, again and again | `wjtest check <ref> --only C12 --repeat 5` (or `wjtest test ... --repeat 5`) |

Each `check` is recorded as a run: its live output on the UI's Activity page, and Stop there
does what Ctrl+C does in the terminal. So is each `wjtest test`, as a whole: everything its
terminal shows (the images built, each target's steps, the summary), its targets' results, and
Report and PDF when it ends; its machines' deploy and check are runs of their own as well. Its
log is in the run's folder too, in `.console/log.txt`.

## Debugging checks

- `wjtest ssh <ref>` and look around; `~/.cache/wjtest/checks/` is the bundle as it was last
  copied in, and `~/.cache/wjtest/out/` its last output.
- `wjtest test <target> --watch` opens a VNC viewer on the container and keeps it running
  after the checks, until Ctrl+C.
- In the UI, open the VM to watch its screen while the checks run.
- `wjtest shot <ref>` takes a screenshot at any moment.
