# AI agents

An AI agent (Claude Code, Codex, Gemini CLI, Cursor and others) can use wjtest from its
terminal, as a person does. Start it off with:

```
wjtest agent-info
```

That prints a one-page guide, what's on this computer, and the agent's limits.

```
   AI agent ──┬── its terminal: wjtest … --json ──┐
              └── MCP: wjtest mcp (tools) ────────┼──► wjtestd ──► VMs, containers, screens
                                                  │     ▲
                   the same rules and limits ─────┘     └── user: allow, refuse, watch
```

So an agent finds it without being told, put the guide in the project:

```
wjtest agent-info --write AGENTS.md                      # or CLAUDE.md
wjtest agent-info --write .claude/skills/wjtest/SKILL.md # a Claude Code skill
```

In AGENTS.md or CLAUDE.md it's a part of its own, between two markers: running it again brings
that part up to date and leaves the rest of the file as it is.

### MCP

An agent that speaks MCP can use wjtest's tools instead of its terminal:

```
claude mcp add wjtest -- wjtest mcp
```

(Other agents: a stdio server, the command `wjtest mcp`.) Each tool runs the wjtest command it
names with `--json`, under the same rules and limits, and gives back the same JSON object.
`wjtest_command` runs any other command. What the server adds:

- **Pictures as images.** `wjtest_shot` and `wjtest_compare` give the picture back as an image, as do `wjtest_click`, `wjtest_type`, `wjtest_key` and
  `wjtest_wait` with `shot`. Pictures are at most 1280 pixels on their longest side
  (`max_size`; 0 for full size). `region` and `window` give only part of the screen. The
  server remembers what each screen's last picture showed, so X and Y are always that
  picture's pixels. It changes them to the screen's pixels itself.
- **`wjtest_desktop`** starts a container desktop with an app on it and returns its ref
  (`container:<name>`).
- **`wjtest_app`** installs an APK on an Android device, starts or stops an app, or reads the
  device's log (see [Android devices](#android-devices)).
- **`wjtest_find`, `wjtest_elements` and `wjtest_click` with `on`** find things on the screen
  without a picture (see [Screens](#screens)).
- **`wjtest_compare`** shows what changed on a screen since its last picture: the share that
  changed, where, and the new picture with the changes outlined.
- **Asking the user.** When a call is refused, the user is asked (see [Asking the user](#asking-the-user)).
  The server waits up to 2 minutes for their answer, then makes the call if they allowed it.
- **Progress.** When the client asks for progress, a long call (`wjtest_lease`, `wjtest_run`,
  …) sends wjtest's log lines as MCP progress notifications. `detach` still works.
- **Results as data.** A failed run gives back each failed test's message, where its report
  keeps one (JUnit, `go test -json`). It also gives the last 40 lines of its log and a
  `log_uri`.
- **Resources.** The last runs are resources: `wjtest://run/<id>` (its record), `/log`,
  `/report` and `/artifacts/<path>`.

## What an agent may do

| It may | It may not, unless the user allows it |
|---|---|
| Run commands, checks and tests | Stop or delete what it didn't make |
| Use fresh VMs and containers, and their screens | Change machines, environments or aliases it didn't make |
| Add machines, images, environments, aliases, recipes and pack repositories of its own | Keep a VM with no time limit |
| Stop and delete what it made | Use this computer's own screen, physical machines or phones |
| Look at anything, and try any `--dry-run` | Change sharing, users, nodes, phones or services, or use `--local` |

An agent may have **3 VMs and 3 containers at once, for 2 hours each**. Its Android devices
count with its VMs. A fourth waits its turn until one of the three ends. wjtest ends them when the time is up. (Containers it started with Docker directly, and not through wjtest, aren't counted.)
Each node of a [group](groups.md) counts as a container, wherever it runs; a group of more than the
limit is refused before any of it starts. The container of a group test's `command` isn't counted,
nor is a network's own. An agent puts containers only on [networks](networks.md) it made.
The user's own commands have no such limits.

### Changing that

The user runs these in a terminal. They're refused when an agent runs them.

| Command | Does |
|---|---|
| `wjtest agent status` | The limits, what's allowed, and what agents made |
| `wjtest agent allow others --for 30m` | Allow something, here for 30 minutes |
| `wjtest agent deny others` | Take it back |
| `wjtest agent limits --vms 2 --containers 2 --hours 1` | Change the limits |
| `wjtest agent cleanup` | End what agents have running: VMs, Android devices, containers, groups, networks, kept runs, background commands. Machines, images and environments stay. An agent can run it too: it ends only its own. `--agent NAME`: one agent's. |

| Permission | Lets agents |
|---|---|
| `others` | Stop and delete VMs, containers, groups, networks, images, runs, layers and pack repositories they didn't make |
| `change` | Change machines, images, environments, aliases, recipes and settings they didn't make; open a VM's or container's ports on this computer |
| `keep` | Keep VMs with no time limit, extend them, start kept ones; kept Android devices |
| `screen` | Use this computer's own screen, physical machines and phones |
| `admin` | Sharing, nodes, users, services, setting up physical machines, joining phones, sharing opened ports on the network, `--local` |

### Asking the user

When an agent is refused, wjtest also asks the user:

```
  agent: wjtest vm discard …  ──► refused (exit 77), request q-1a2b3c4d made
                                        │
            ┌───────────────────────────┼─────────────────────────────┐
       UI: AI mark glows pink     tray: ⚠ badge blinks,       terminal: wjtest agent
       and a notice               a notification, a menu      requests / grant / refuse
            └───────────────────────────┼─────────────────────────────┘
                                 the user answers
                                        │
  agent: wjtest agent wait q-1a2b3c4d ◄─┴─ 0 allowed (for 30 min) · 77 refused · 75 not yet
```

The request appears:

- on the UI's **AI agents** page (the **AI** mark at the top), with **Allow for 30 min** and
  **Refuse**. The **▾** beside **Allow** offers 2 hours, the rest of the day, or always;
- in the tray, as a notification and at the top of its menu, with the same choices;
- in a terminal: `wjtest agent requests`, then `wjtest agent grant q-… [--for 1h]` or
  `wjtest agent refuse q-…`.

The refusal names the request. The agent waits for the answer with `wjtest agent wait q-…`:
exit status 0 means allowed, 77 refused, and 75 no answer yet. Over MCP, the server waits for
the agent. Only the user can answer, never an agent, regardless of the agent's permissions. A request that gets no
answer within 30 minutes expires.

### Allowing ahead of time

Rather than wait for a request, a permission can be allowed before agents need it: going out
for an hour while an agent works, say. One allowance covers every AI agent on this computer.

```
  ┌ What agents may do ─────────────────────────── 1 allowed ──────────────┐
  │ Others' things  others   ○ Not allowed                     [Allow ▾]   │
  ┃ Changes         change   ● Allowed · 1 h 25 min left  [+30 min] [Change ▾] [Take back] │
  │ Kept VMs        keep     ○ Not allowed                     [Allow ▾]   │
  │ This screen     screen   ○ Not allowed                     [Allow ▾]   │
  │ Admin           admin    ○ Not allowed                     [Allow ▾]   │
  └────────────────────────────────────────────────────────────────────────┘
       Allow ▾ :  30 min · 2 hours · Rest of the day · Always (until taken back)
```

- **The UI:** the **What agents may do** panel on the AI agents page.
- **The tray:** **AI agents may…** in its menu, one submenu for each permission.
- **A terminal:** `wjtest agent allow change --for 2h` (without `--for`: until
  `wjtest agent deny change`).

Five minutes before a time-limited allowance ends, wjtest says so: a notice in the UI with
**Add 30 min**, and a tray notification. Agents are told too: every `--json` result of a
command that needed it carries `"allowed_for": {"change": 240}` (seconds left), and in the last
five minutes a warning, so an agent with more to do can tell the user in time. Over MCP the tool's
result also gets an `allowance_note`. Only the user can extend it: an agent can only ask.

```
  allowed for 2 h ──────────────────────────────────┬──── 5 min ────┐
                                                    │               │
                          user: UI notice, tray ◄───┤               ├── ends: agents ask again
                          agents: allowed_for, a warning ◄──────────┘
```

### A whole lab

Allowances cover the nodes too. Agents working from this computer may do on every node it has
**control** of (the node's Lab) what is allowed on this computer: one place
for the whole lab.

```
  the user allows "others" here (one place: the UI, the tray, or wjtest agent allow)
                    │
  agent here ── wjtest … --on lab1 ──► this daemon ─────────────────────────► lab1's daemon
                                       checks this computer's allowances,     the caller has control?
                                       sends them along                       yes: goes by them
                                                                              no:  by lab1's own
            ◄── refused on lab1: asked HERE, "on lab1: …" ◄──────────────────────┘
```

- **Asked on this computer.** When a node refuses one of this computer's agents, the request appears on this
  computer's AI agents page and tray, named "on lab1: …". Allowing it there covers every node.
  The node asks nothing itself.
- **Jobs too.** What an agent starts on a node (a run, a build) goes by the same allowances.
  An allowance taken back reaches the node with the agent's next request; "always" ones are
  kept there for an hour after the last one.
- **Who decides.** Only a computer with control of a node speaks for its agents there. One that
  can only test on it, and agents running on the node itself, go by the node's own allowances.
- **The node's owner can keep it to their own.** The switch under **What agents may do** on the
  node's AI agents page ("Agents from computers with control of this one follow those
  computers' allowances"), or in its config:

  ```toml
  [agents]
  lab = "own"
  ```

### Seeing what agents did

The UI's **AI agents** page lists each agent that used wjtest lately. For each one it shows
what it has running, with **Stop all** (for one agent or all of them), and its record. The
record holds every picture of a screen it took and every click, key and text it sent through
wjtest, newest first. The last 300 are kept, for 14 days. On the Activity page, an agent's
name links to its record.

### What this doesn't protect against

**It prevents mistakes. It is not a lock.** An agent runs as the user, so one that sets out to get
around the rules can: it could delete files itself, or call Docker directly. For a real barrier,
run the agent as another user.

wjtest knows an agent by what its program sets: Claude Code's `CLAUDECODE`, Codex's, Copilot's,
Gemini CLI's, Cursor's and OpenCode's own variables, or the shared `AI_AGENT` (its name, not its
version: `goose@1.2.3` is `goose`). `AGENT` counts only when it names an agent program.
`WJTEST_AGENT=<name>` names one explicitly. Two sessions of one agent are two agents, each with
its own VMs: by the session id its program sets (Claude Code, Codex, Copilot), else by the agent
program's own process.

**The web UI.** An agent that uses a browser gets a link of its own: `wjtest ui --print` in its
terminal gives one whose session is the agent's, held to the same rules, and the page says
**AI agent** beside wjtest's name. An agent working in a page the user opened acts as the user:
give it its own link instead. For a command of the user's own in an agent's terminal, put
`WJTEST_AGENT=off` in front.

On another computer (a node), that computer's own rules apply, and it needs to run the same
version of wjtest as this computer.

## `--json`

On any command: exactly one JSON object on stdout, always this shape. Logs go to stderr.

```
{"ok": true, "status": "done", "exit": 0, "command": [...], "data": ..., "output": "...", "error": null}
```

- `data` is the result as data, for the commands that have one; `output` is what was printed (its
  last 64 KB).
- For `ssh`, `task` and `shell`, put it first: `wjtest --json ssh <ref> -- ls`.

| `exit` | `status` | Means |
|---|---|---|
| 0 | `done` | It worked |
| 1 | `failed` | What it ran failed (`run`, `ssh`, `task`: the command's own status) |
| 2 | `usage` | The command line is wrong |
| 70 | `error` | wjtest couldn't do it |
| 75 | `busy` | Held, leased, or at a limit: try again later |
| 77 | `refused` | An agent isn't allowed to |
| 130 | `cancelled` | Stopped |

A command that wjtest runs can itself exit with one of these. For `run`, look at `error` in
`data.runs`: it's set only when wjtest was the problem.

## `--dry-run`

On a command that deletes or stops something, says what it would delete or stop, and does
nothing. Stopping: `container stop`, `vm down|kill`, `runs stop`, `cancel`. Deleting: `vm rm|reset|discard`,
`machine remove`, `container rm|rm-image`, `image rm|gc`, `layer rm`, `env rm|off`, `alias rm`,
`runs rm|discard`, `blueprint delete`, `release`, `clean`, `agent cleanup`, `container tools --rm`,
`recipes remove`.

## Long commands: `--detach` and `wait`

```
id=$(wjtest vm create debian-13 --detach)
wjtest wait $id
```

`--detach` starts the command in the background and prints its id at once. `wait` gives its result
and its exit status. If it isn't done in 90 seconds (`--timeout S`), `wait` gives up with exit
status 75 and the command goes on: wait again. `wjtest jobs` lists what's in the background,
`wjtest cancel <id>` stops it. Results are kept for a week. `wait` also takes a job (`j-...`) or
a run (`r-...`).

It's for `run`, `test`, `check`, `deploy`, `task`, `prepare`, `lease`, `machine add`,
`vm create|update|setup|up|reset|tools`, `container build|setup|update|tools`, `image gc|push`,
`blueprint verify` and `runs again`.

## Android devices

An agent starts an Android emulator device on a computer where that Android version is
installed (`wjtest agent-info` lists the versions here and on each computer this one uses, the
phones joined here and the kept devices), and uses it as it uses a VM:

```sh
wjtest lease android-35@host                  # prints its ref: host/<serial> (<computer>/android-35@host: another's)
wjtest android install host/emulator-5600 app.apk
wjtest android start host/emulator-5600 com.example.app
wjtest shot host/emulator-5600 -o s.png       # click, type, key, find, elements and wait too
wjtest android log host/emulator-5600 com.example.app
wjtest release host/emulator-5600
```

Over MCP: `wjtest_lease`, the screen tools on its ref, and `wjtest_app` for its apps (`install`
with `apk`, `start` and `stop` with `package`, `log`).

| An agent may | It may not, unless the user allows it |
|---|---|
| Start emulator devices, use them, install apps, stop them | Stop or use a device it didn't start (`others`) |
| Look at any device's screen, elements and log | Use a phone joined to the computer (`screen`): real hardware, as a physical machine is |
| | Keep a device's state (`--kept`, `keep`), or forget a kept device it didn't make (`others`) |
| | Join, change, pair or remove phones (`admin`) |

Its devices count with its VMs (3 at once, 2 hours each), and `wjtest agent cleanup` ends them.
Accepting Google's licence for the Android SDK is the user's alone ([Google's
licence](mobile.md#googles-licence)).

## Running containers

`wjtest container ps` lists wjtest's running containers (`--all`: stopped ones too), whose they
are, and how long they have left.

## Screens

| Command | Does |
|---|---|
| `wjtest shot <ref> [-o F]` | A picture of the screen. `--region X,Y,W,H`, `--window TITLE`: only part of it. `--scale F`, `--max-size N`: smaller |
| `wjtest click <ref> X Y` | Click there. Also `--double`, `--right`, `--middle`, `--move`, `--drag X2 Y2`, `--scroll up\|down` |
| `wjtest click <ref> --on TEXT [--role R]` | Click the element (or text) with TEXT in its name |
| `wjtest type <ref> TEXT [--enter]` | Type text (as on a US keyboard). `--in-session`: typed by the desktop itself (xdotool), regardless of its keyboard layout |
| `wjtest key <ref> KEY...` | Press keys: `return`, `ctrl+s`, `alt+f4` |
| `wjtest windows <ref>` | The open windows: title, app, position and size |
| `wjtest elements <ref> [--window T]` | Every button, field, menu and label (the accessibility tree), and where each is |
| `wjtest find <ref> TEXT` | Where TEXT is: an element with it in its name, else read off the picture (needs `tesseract` on this computer) |
| `wjtest compare A.png B.png [--out F]` | How two pictures differ, and where; `--out`: the second, the changes outlined |
| `wjtest wait <ref> --still [S]` | Wait until nothing on the screen moves for S seconds (2) |
| `wjtest wait <ref> --change` | Wait until something does |
| `wjtest wait <ref> --window TITLE` | Wait for a window with this in its title |
| `wjtest wait <ref> --gone TITLE` | Wait until there is none |

`<ref>` is a VM, or `container:<name>`. X and Y are pixels in the picture. `--shot F` on
`click`, `type`, `key` and `wait` takes a picture after. On `click`, `--region`, `--scale` and
`--max-size` mean X and Y are pixels of a picture taken with those flags. GNOME on Wayland has
no screen in a container (`windows` still works there): use a VM.

`elements` and `find` read the accessibility tree in the desktop session:

- Linux: AT-SPI. GTK apps take part on their own. A Qt app needs
  `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`. Chromium and Electron need
  `--force-renderer-accessibility`. On Wayland, places are within each window.
- Windows: UI Automation.
- macOS: the Accessibility API.

An app that doesn't take part shows nothing. `find` then reads the picture instead (OCR).
`type --in-session` works on containers and on Linux VMs on X11. It can type characters a US
keyboard doesn't have, though a character the desktop can't map may be left out.
