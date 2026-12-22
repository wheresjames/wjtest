# The daemon: wjtestd

`wjtestd` is wjtest's service. There is one per computer. It owns everything that outlives a
single command: machines and their images, VMs, containers, leases and their queue, long
jobs such as image builds, and the records of runs. It serves the web UI, and it talks to
other computers' daemons when machines are shared.

It starts by itself when a command needs it. To keep it running, install it as a service
(`wjtest service install`, see [Installing](installing.md#running-the-daemon-as-a-service)).

```sh
wjtest daemon status        # running? its version, pid, where its files are
wjtest daemon start | stop
wjtest daemon run           # in the foreground
```

Its log is `~/.local/share/wjtest/state/wjtestd.log` (when it was started by a command or the
tray); under systemd, `journalctl --user -u wjtestd`.

## What it does and doesn't do

The daemon manages infrastructure. It does not run a project's tests.

- It **never reads `wjtest.toml`**, and never keeps a project's path, source or results.
- It **runs infrastructure jobs**: building, updating and deleting images; starting,
  stopping, resetting and discarding VMs; building container images; diffs and exports of
  disks.
- It **keeps run records**: each run's state, result and log (capped), for the UI. Never
  its artifacts or source.
- **Tests run in the CLI**, in the terminal, in the project's directory. While they
  use a VM, they **hold** it through the daemon.

## How clients reach it

| Listener | Who | How they're trusted |
|---|---|---|
| A Unix socket, `state/wjtestd.sock` | the CLI and the tray | Only the current user can open it (`0600`, in a `0700` directory). |
| `http://127.0.0.1:7310` | the web UI | Programs of the user wjtestd runs as (the browser included; `localpeer.py`), else a session from `wjtest ui`'s one-time code or `ui.json`'s token. `Host`, `Origin` and `Sec-Fetch-Site` are checked. |
| Port 7311 on the network, when sharing is on | other computers' daemons | TLS 1.3 with a client certificate; only paired computers' certificates get through. |
| Port 7312, while sharing is on | a computer pairing | A pairing code's one-time secret, or a request the node must allow. |
| Port 7314, when the LAN UI is on | browsers on the local network | HTTPS, and a paired device's cookie. |

[Security](security.md) explains each one. The UI port is `[node] ui_port` or
`WJTEST_UI_PORT`.

## Leases

A lease is exclusive use of an instance for a while.

- **First come, first served.** Leases are granted in the order they were asked for, as
  soon as their machine can start. There are no priorities, and nothing is stopped to make
  room.
- **Memory.** Every running VM and container counts against wjtest's memory on the computer:
  75% of its RAM by default (`[node] capacity_mb`, Settings › System's **Memory for
  machines**). So do the Android devices running on the computer itself, each its profile's
  memory; one that doesn't fit is refused. A lease waits until its machine's memory fits in
  that, and also in the computer's free memory as it is now (less what VMs granted in the last
  minute are about to take), so other programs' memory is left alone; a queued lease says
  which it waits for. The memory bars show the computer's whole memory: other programs, what
  wjtest's VMs and Android devices hold (measured), containers (their reserved size), what
  wjtest has reserved and they haven't taken yet, and free, with a tick at wjtest's limit; the
  bar's popover is its key.
- **Slots.** Some machines have a limit of their own: two macOS VMs per Mac.
- **Per user.** At most 3 leased VMs per user (`[node] per_user`).
- **Timers.** A lease ends after 30 minutes without activity (`idle_s`), after 8 hours at
  most (`max_s`, extendable once while nobody waits), or 10 minutes after its holder's last
  heartbeat when the holder sends them. Kept VMs (the default VM, workbench VMs with
  `--keep`) have no timers.
- **Warnings** go to the UI and the tray 5 minutes before the idle and maximum times.
- **Activity** is anything that uses the instance: a hold, SSH through the relay, a viewer.

When a lease ends, its instance is stopped and deleted (unless the run asked to keep it).

## Holds

A hold is a test's claim on an instance while it works: `deploy`, `check`, `task`, a run.

- One hold per instance at a time. A second test waits, and so do stops and resets, which
  are refused while a hold is there unless forced.
- A hold lives as long as the CLI's connection to the daemon. If the CLI dies, the hold ends.
- A hold counts as activity, so a long check never lets its lease expire.
- Its label ("myapp check", by user) is what the UI shows as the instance's activity, with
  the test's progress.

Builds of project layers take a hold on the layer, so two builds of the same layer never
run at once: the second waits and uses the first one's result.

## Jobs

```
  queued ──► running ──┬──► done
                       ├──► failed
                       └──► cancelled   (wjtest cancel <id>, Cancel in the UI)
```

A job is an infrastructure operation the daemon runs as a process of its own (`wjtest
--local <command>`), with a log.

```sh
wjtest jobs [--all]         # what's queued and running (--all: recent ones too)
wjtest job <id>             # follow its output
wjtest cancel <id>          # stop it
```

- **Locks** keep two jobs off the same thing: one job per image or instance at a time; the
  next one waits, saying what for ("waiting for image:debian-13-xfce").
- **Cancelling** sends the job's whole process group Ctrl+C, then ends it 10 seconds later. A
  cancelled build leaves what was there before.
- **Where it came from.** Each job records its origin (a terminal, a UI tab, the tray,
  another computer's user), the project and branch the CLI was in, and the command as typed.
  The Activity page groups jobs by them.
- **Restarts.** A stopping wjtestd ends its jobs as Cancel does (Ctrl+C, then made to); the VMs
  and containers they started keep running, as do the Android devices started on the computer
  (with their holders; each keeps its temporary files in wjtest's state, not the service's
  private /tmp). As a systemd service, the user's or a node's (`wjtest node install`), it has
  `KillMode=process`, so restarting it doesn't stop its VMs or devices either (they're in its
  control group; the default would end them all). A node installed before writes its unit again
  with `sudo wjtest node install` (its settings are kept). Jobs a daemon that crashed left queued or running are marked
  cancelled ("wjtestd stopped while it ran") when it starts again.
- **Retention.** Every hour: jobs (records and logs) past the newest 2,000 and older than 30
  days go, as do released leases past the newest 2,000 and older than 90 days (runs: 1,000 and
  90 days).

### The build queue

Image builds are heavy: CPU, disk, network, often a whole VM's memory. So wjtestd runs at most
**two at a time**, and the rest wait in a queue, in the order they were started.

```
   building:  [ debian-13-xfce  ███████░░░ ]   [ windows-11  ██░░░░░░░░ ]
   queued:      fedora-45-kde (next) ─► ubuntu-24.04-gnome (1 more before it)
   not queued:  vm up, vm down, discard, runs ─► start at once
```

These take a place in the queue:

- VM images: `vm create`, `vm update`, `vm setup`, `vm bootstrap` (the UI's Build, Update,
  Rebuild base, Update setup);
- container images: `container build`, `container setup`, `container update`;
- `blueprint verify`.

Starting, stopping and deleting machines, and runs, never wait for a build.

A queued build shows as **queued** on its machine's row, and its status line and Activity row
say where it is: "waiting: 2 builds at a time (next)", "(2 more before it)". It moves up as
builds finish. Cancelling a queued build takes it out of the line. An update waiting behind
another build of the same image doesn't take one of the places meanwhile.

Change the limit in `~/.config/wjtest/config.toml` (read when wjtestd starts):

```toml
[host]
builds = 3
```

## Progress

What runs against an instance shows on its row and page as a bar with a percentage (or a
moving bar: under way) and a status line. Progress comes from:

- the CLI's own commands, on their hold: `deploy` ("copying the source", "building and
  installing"), `check` ("copying the checks in", "running the checks", "checks passed"),
  `wjtest test` (each machine's share of the whole);
- scripts on this computer: `wjtest progress <ref> [PERCENT] [STATUS...]`, or `--clear`;
- inside a QEMU VM: `curl -d '40 building' http://10.0.2.100/`, which QEMU forwards to the
  daemon as that VM's (see [Writing checks](checks.md#progress)).

Progress from a script or a guest ends 5 minutes after its last update. Only the instance's
holder or owner (and this computer's own user) can set it.

## Events

The UI and the tray follow what happens through an event stream (a WebSocket, with a polling
fallback): leases granted and ended, holds, jobs and runs changing state, progress, errors.
Nav tabs show a count of what runs on each page, from the same source.

## Restarting it

`POST /daemon/restart` starts wjtestd again with the code installed now, in the same process
(its service manager sees nothing stop), and restarts its tray and desktop widget if they run.
Its own user may ask, or a computer with control of it: **Restart wjtest…** in a computer's
menu in the Lab. It's refused while jobs run or VMs are leased, unless
forced (the page asks first).

## Status, for the widget

`GET /status` is what the [widget](web-ui.md#the-widget) shows, in one call: the tests held
here (who, what, since when, their progress), leases queued, builds, the last runs, AI agents
at work, the machine's load, and whether this computer's own desktop is under test. `?lab=1` adds a line
for each node this computer uses (each node's own `/status`, over the mutual-TLS link) and
for each physical machine it drives. Other computers' users see a node's `/status` without
runs, and without who tests unless `[node] status_users` allows it. A [group](groups.md)'s containers are one
of the running rows (`group`, `nodes`, `from`).

`GET /widget` says whether this computer's widget runs and starts at login, and `POST /widget`
(`{running, at_login, stacking}`) changes that: Settings › System's **Desktop widget**. Started from
wjtestd, the widget runs in a systemd user unit of its own (`wjtest-widget`), or a launchd job
in the GUI session on macOS, so restarting wjtestd leaves it running. `/physical/<name>/widget`
asks a physical machine over SSH, and `POST .../install|uninstall` runs `wjtest physical widget`
as a job.

The load is sampled every 2 seconds, only while someone asks (it stops a minute after the
last `/status`).

While a physical machine reached over SSH is leased, wjtestd keeps a marker file on it for
the widget there ([Physical machines](physical-machines.md#the-widget-there)).

## AI agents

wjtestd keeps track of AI agents working through wjtest ([AI agents](agents.md)):

- **What each made**: VMs, containers, kept runs, background commands, so an agent can be
  limited to its own and `wjtest agent cleanup` ends what it left.
- **Requests**: when an agent is refused something, wjtestd records a request (`q-1a2b3c4d`)
  that the user answers in the UI, the tray or a terminal. Unanswered, it goes after 30 minutes.
- **Its screen record**: each picture an agent took and each click and key it sent, for the UI's
  Agents page. The newest 300 entries per agent are kept, for 14 days.
- **`/status`** lists the agents active in the last 10 minutes, and whether one is asking, for
  the widget and the tray. Only this computer's own user sees them.

## Where it keeps its state

`~/.local/share/wjtest/state/`:

| | |
|---|---|
| `wjtestd.sqlite` | Leases, jobs, runs, events and settings. |
| `wjtestd.sock` | The Unix socket. |
| `wjtestd.log` | Its log. |
| `jobs/<id>.log` | Each job's output. |
| `runs/<id>.log` | Each run's log (capped at 20 MB). |
| `ui-token` | The token local programs (the tray, the CLI on Windows) reach the daemon with (`0600`). |
| `ui-sessions.json` | Browsers' sessions, as hashes (`0600`); delete it, or run `wjtest ui --sign-out`, to end them. |
| `diffs/`, `exports/` | Disk diffs (the last 20) and exports (deleted a day after they're made: `[node] exports_s`). |
| `agents.json` | What AI agents made here, and which agent made it. |
| `agent-sessions/<agent>/` | Each agent's screen record: what it looked at and did, with the pictures. |

## Its own settings

`[node]` in `~/.config/wjtest/config.toml` holds the daemon's settings: capacity, lease
limits and timers, the UI port, sharing. [Configuration](configuration.md#node) lists them.
