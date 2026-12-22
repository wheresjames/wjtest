# Using VMs

Once a machine is built (see [Machines](machines.md)), it runs as VMs. A VM is an
instance of the machine: a thin overlay on the machine's image that holds everything the VM
writes. One machine can have many VMs at once: its default one, fresh leased ones
for tests, and named VMs on any layer (the [workbench](workbench.md)).

Linux and Windows VMs run in QEMU with KVM (or Apple's Hypervisor framework on a Mac). macOS
VMs run in Apple's Virtualization framework (see [macOS](macos.md#macos-vms)).

## Refs: naming a VM

| Ref | Means |
|---|---|
| `debian-13-xfce` | The machine's **default VM**. |
| `debian-13-xfce/l-1a2b3c` | A **leased** VM. |
| `debian-13-xfce/dbg` | A named VM, `dbg` (the workbench). |
| `lab1/debian-13-xfce/l-1a2b3c` | A VM on the node `lab1` (see [Sharing](sharing.md)). |

## The default VM

The bare machine name means the machine's default VM:

```sh
wjtest vm up debian-13-xfce         # start it (made on first use)
wjtest ssh debian-13-xfce
wjtest deploy debian-13-xfce        # from a project
wjtest vm down debian-13-xfce
```

When a VM stops, wjtest keeps when and why with it (`wjtest vm down`, and by whom; idle or maximum
time; the daemon restarting; the VM stopping by itself: its guest shut down, or it crashed).
A command that finds it stopped, `vm list` and `wjtest term` coming back to it say so: "stopped
at 11:02: the VM stopped by itself".

The default VM is kept until discarded, opens in a window with sound, and belongs to
whoever first used the name. Made from a project's directory, it starts on the project's
layer. `vm reset` puts it back on the machine's current image (the project's layer, from the
project), and `vm discard` deletes it, so the next use makes a new one.

## Leased VMs

A lease provides a fresh VM to use and throw away:

```sh
wjtest lease debian-13-xfce              # prints debian-13-xfce/l-1a2b3c
wjtest deploy debian-13-xfce/l-1a2b3c
wjtest check debian-13-xfce/l-1a2b3c
wjtest release l-1a2b3c                  # stop and delete it
```

A leased VM is headless and quiet. Watch it in the UI, or ask for a window with `--display
gtk`. It's deleted when it's released.

| Option | Meaning |
|---|---|
| `--display gtk\|sdl\|egl-headless\|none` | A window here, or headless (the default). |
| `--idle MIN` | End after MIN minutes without use, if shorter than the node's limit. |
| `--no-wait` | Return at once even when the lease is queued. |
| `--no-prepare` | From a project: start on the setup layer, not the project's layer. |
| `--on LAYER` | Start on another layer: `base`, `setup`, a saved layer's name. |
| `--node NAME`, `--auto` | Where it runs: see [Where tests run](sharing.md#where-tests-run). |
| `--emulated` | Allow a machine of another CPU, run emulated. |
| `--network NAME`, `--as NAME` | A Linux VM on a [network](networks.md#vms) with other VMs and containers, under that name there. |

### How long a lease lasts

| Timer | Default | Meaning |
|---|---|---|
| Idle | 30 minutes | No test, SSH, viewer or other activity for this long ends the lease. A test holding the VM counts as activity, so a long check never lets it expire. |
| Maximum | 8 hours | The lease ends then at the latest. `wjtest extend <lease>` adds 8 hours, once, if nobody is waiting for the machine. |
| Grace | 10 minutes | When the holder's daemon sends heartbeats (a lease on another computer) and they stop, the lease ends this long after the last one. |

A warning comes 5 minutes before the idle and maximum times run out (in the UI and the tray).

```sh
wjtest leases           # this computer's: what it holds, what waits, time left
wjtest leases --all     # everyone's, ended ones too
wjtest extend l-1a2b3c
wjtest release l-1a2b3c [--force]
```

### When a lease has to wait

```
  wjtest lease ──► memory free?  ──► under the limit?  ──► (macOS) a slot free? ──► granted
                       │ no               │ no                    │ no
                       └──────────────────┴───────────────────────┴──► queued, first come
                                                                        first served
```

Leases are first come, first served. A lease is granted when the computer has the memory
for it (75% of its RAM by default, shared by all running VMs and containers), the user is
under their limit (3 leased VMs each by default), and, for macOS VMs, a slot is free (two per
Mac). Until then it's **queued**, and `lease` waits, showing its place. There are no
priorities and nothing is ever stopped to make room.

The limits are settings in `config.toml`'s `[node]` table: see
[Configuration](configuration.md#node).

## Starting, stopping, resetting

```sh
wjtest vm up <ref>          # start (a window for the default VM, headless for leases)
wjtest vm down <ref>        # clean shutdown (ACPI; forced after 60 s)
wjtest vm kill <ref>        # stop at once
wjtest vm reset <ref>       # throw away what it wrote: back to the layer it was made on
wjtest vm discard <ref>     # delete a stopped VM
wjtest vm list              # machines, versions, VMs, ports, evaluation expiry
```

`down`, `kill`, `reset` and `discard` refuse while a test holds the VM. `--force` overrides
the hold.

All of these run as jobs in wjtestd, so they show on the Activity page, and the UI's buttons
do the same.

### Suspending

```sh
wjtest vm suspend <ref>         # save a running kept VM's memory and stop it
wjtest vm up <ref>              # resumes it where it was
wjtest vm forget-state <ref>    # drop the saved memory: the next up boots fresh
```

Suspending works for kept Linux VMs without GL graphics (a VM with `modern` hardware and a
display uses GL, so it can't be suspended). It doesn't work for Windows VMs.

### Choosing the session

Linux machines with both an X11 and a Wayland session can log in to either:

```sh
wjtest vm session debian-13-gnome wayland      # from the next boot
wjtest vm session debian-13-gnome x11
```

## Using a running VM

```sh
wjtest ssh <ref>                        # a shell as tester
wjtest ssh <ref> -- ls -la              # one command (in /bin/sh on macOS too, whose login shell is zsh)
wjtest cp ./file <ref>:/tmp/            # copy in (exactly one side is <ref>:<path>)
wjtest cp -r <ref>:/var/log ./logs      # copy out
wjtest shot <ref> [-o file.png]         # a screenshot, into the current directory by default
wjtest vm tools-update <ref>            # install the current wjtest tools again, over SSH
```

SSH goes through wjtestd's relay, so it works the same for a VM on another computer. To use
the system's own `ssh`, `scp` or `rsync`:

```sh
ssh -o ProxyCommand="wjtest relay <ref>" tester@guest
```

`shot` asks QEMU for the screen (through QMP), and falls back to a screenshot from inside the
session.

### Driving its screen from the command line

A VM's desktop can be worked from a terminal or a script, with no viewer at all: look, find,
click, type, and wait for the screen to settle.

```
   wjtest shot ──► look at it ──► wjtest find / elements ──► wjtest click --on "Save"
        ▲                                                            │
        └──────────── wjtest wait --still  ◄─────────────────────────┘
```

```sh
wjtest shot debian-13-xfce -o now.png             # a picture (--region, --window, --scale)
wjtest windows debian-13-xfce                     # the open windows: title, app, where, size
wjtest elements debian-13-xfce --window Settings  # its buttons, fields and menus, and where
wjtest find debian-13-xfce "Left-handed"          # where that text is on the screen
wjtest click debian-13-xfce --on "Left-handed"    # click it by name
wjtest click debian-13-xfce 640 400 --double      # or by position
wjtest type debian-13-xfce "hello" --enter
wjtest key debian-13-xfce ctrl+s
wjtest wait debian-13-xfce --still 2 --shot after.png   # until nothing moves for 2 s
wjtest compare now.png after.png --out diff.png   # what changed, outlined in red
```

- **X and Y** are pixels of the picture. On `click`, `--region`, `--scale` and `--max-size` mean
  they're pixels of a picture taken with those same flags.
- **`elements` and `find`** read the desktop's accessibility tree: AT-SPI on Linux (GTK takes
  part by itself; Qt needs `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`; Chromium and Electron need
  `--force-renderer-accessibility`), UI Automation on Windows, the Accessibility API on macOS.
  When an app doesn't take part, `find` reads the picture instead (OCR, with `tesseract` on this
  computer).
- **`type`** types as on a US keyboard, over VNC. `--in-session` has the desktop type it
  instead (containers and Linux VMs on X11), regardless of its keyboard layout.
- **`wait`** also takes `--change` (until something moves), `--window TITLE` and `--gone TITLE`.
- `--shot F` on `click`, `type`, `key` and `wait` takes a picture after.
- The same commands work on a container's desktop: `container:<name>` as the ref.

## Displays and sound

| Variable | Values | Default |
|---|---|---|
| `WJTEST_VM_DISPLAY` | `gtk`, `sdl` (a window), `egl-headless` (no window, GL rendering), `none` | a window for the default VM; headless for others |
| `WJTEST_VM_AUDIO` | `pipewire`, `pa`, `none` | PipeWire when QEMU has it, else PulseAudio |
| `WJTEST_VM_MEMORY`, `WJTEST_VM_CPUS` | sizes | the machine's |
| `WJTEST_VM_CPU` | QEMU's `-cpu`, as given (e.g. `host,hv-passthrough`) | `host` (Windows: with Hyper-V's enlightenments, and its CPUID level capped at 30 on hosts that report more, so Hyper-V and WSL2 can run inside); `max` when emulated |

A headless VM's screen is still there: the UI shows it live (over VNC, relayed through
wjtestd), and screenshots work. A computer without a GPU render device can set `[node]
vm_display = "none"` for headless VMs.

VMs started from the UI or by another computer's user have no window or sound here; their
screen is in the UI.

## A VM's page in the UI

Click a VM on the Machines page (QEMU or Apple Virt) to open it in a tab of the Running page:

- **Its screen**, live. The holder of its lease (or its owner) has keyboard and mouse;
  everyone else watches. The holder can hand input to another user and take it back.
  The layout buttons show the screen and the tabs, the tabs only, the screen with the tabs
  folded, or **Focus**: the screen alone, without the page's header or tabs (another layout
  button brings them back). Beside them:
  - **Full screen** gives it the whole display. In Chrome and Edge, keys such as Alt+Tab
    and the Windows key go to the guest, and holding Esc leaves full screen. In other
    browsers, Esc leaves full screen and the browser keeps those keys.
  - **Pop out** opens the screen in a browser window of its own, for a second monitor.
    The page's copy disconnects until that window closes, or until **Show it here** is clicked.

  - **Clipboard** (for whoever may give the screen input):
    - **Type clipboard** enters this computer's clipboard text as keystrokes, so it works at a
      login prompt, in an installer or on a text console. The guest needs a US keyboard layout,
      and only that layout's characters can be typed. Text of several lines is shown first, as
      each line end presses Enter. A long text can be stopped.
    - **Copy to VM** and **Copy from VM** put text on the clipboard of the desktop session of
      `tester`, and fetch it, up to 512 KiB. Nothing is copied unless asked. Linux uses `xclip`
      (X11), `wl-clipboard` (Wayland) or wjtest's GNOME Shell extension, which the setup and the
      wjtest tools install; **Update** in the Tools tab adds them to a VM that lacks them. On
      Windows each copy takes about 5 seconds.

  Container screens and the host's Screen tab have the same buttons; an install's screen
  has Full screen, Pop out and Clipboard. The host's and an install's only type.
- **The serial console**, live.
- **A terminal**: a shell over SSH in the browser, for whoever may give it input. Ctrl+Shift+C
  copies the selection, as does Ctrl+C while there is one; Ctrl+Shift+V and Shift+Insert paste.
  Ctrl+V goes to the program. The Copy and Paste buttons do the same.
  - **It comes back** after the page is reloaded or left for up to a minute, with its recent output.
    Only the browser tab that opened it has it.
  - **Pinned** (the pin on its tab), it stays without any page, and every view of the VM shows it.
    Holding its × ends it for all of them.
  - Shown in several views, it has the size of the one last typed in or clicked; in a smaller one
    it scrolls.
  - It ends with its shell, the VM or wjtestd, and when the VM's lease changes hands. A terminal,
    pinned or not, doesn't keep a leased VM from being stopped for being idle.
  - A physical machine that is this computer itself (`transport = "local"`) has plain terminals, which
    end with the page.
  - On another computer's VM, that computer keeps it, and needs wjtest 1.3.5 or later.
- What holds it now ("myapp check by alice"), with progress, and the lease's time left.
- **Up**, **Down**, **Kill**, **Reset**, **Discard**, **Release**, **Extend**, **Suspend**, and
  for the [workbench](workbench.md) **Save as layer…**, **Checkpoint…**, **Keep** / **Make
  temporary**.
- **Network**: what the guest talks to while it runs (see below).
- **Ports**: the VM's ports opened on this computer ([below](#the-ports-tab)).

### The Network tab

The Network tab shows a running VM's network activity. Each destination gets a row with its
address and the name the guest looked up for it, port, protocol, packets and bytes each way,
and whether anything answered. The tab also lists the guest's DNS lookups, including the
`.local` names it asks of the local network by multicast DNS (marked mDNS; service browsing
such as `_ssh._tcp.local` is left out). wjtest's own
traffic (SSH, the forwards, progress) and network setup (DHCP, multicast, IPv6 neighbour
discovery) are hidden unless requested.

In Linux, Windows and macOS guests, the tab also says **which process** made each connection and
each name lookup, traced inside the guest over SSH for as long as wjtest watches. Hover over a
process name to see its parents (up to six of them). A project's
[`[network] processes`](projects.md#network) match a process started by one of them however far
down, within those six.

- **Linux:** `bpftrace` (eBPF), as root.
- **Windows:** the Windows Filtering Platform's audit events (5156 allowed, 5157 blocked) and
  the DNS client's events, which PowerShell receives as they're written (it takes next to no
  CPU while nothing happens), as `tester`, an administrator. wjtest switches that auditing on
  while it watches and sets it back as it was when the watch stops. (If the VM stops first, the
  auditing is still on in it, and the next watch's end sets it back.) Windows' SSH server
  doesn't end a session's programs when the connection closes, so the trace also looks after
  itself: one at a time, and each for at most ten minutes, with wjtest starting the next. A
  program that has already ended by the time its event comes (a short-lived `curl.exe`, for example) is
  named from its path, without parents.
- **macOS:** `tcpdump` on Apple's `pktap` interface, which gives each packet's process, as root
  (tester's `sudo`). A lookup is named after the program that asked: `mDNSResponder` sends
  every DNS query, but `pktap` says on whose behalf (not for its multicast queries: a `.local`
  lookup on macOS shows no process). Only what reaches the network card is
  seen: a connection that fails inside the guest (no route) doesn't show.

The trace catches what the outside can't:
- **not sent:** a connection or lookup a program tried that never reached the wire, for
  example with no route on a blocked machine;
- **cached:** a lookup answered from the guest's own cache;
- **local resolver:** a lookup sent to the guest's resolver (`127.0.0.53`), which asks on.

Lookups are named after the program that asked, not the resolver that sent the query. That
covers programs using the C library's resolver, which is nearly all of them; Go's own
resolver is an exception. wjtest's setup installs `bpftrace` where the distribution has it.
On a machine without it the tab says the processes aren't traced, and shows everything else.
**Rebuild setup** installs it on a machine whose setup lacks it.

**Names.** A destination's name is the one the guest asked the server for, when the connection
says it: TLS's server name (sent in the clear when an HTTPS connection starts) or plain HTTP's
`Host`. Otherwise it's the name a lookup gave the address, which can be one of several names of
a shared server. Hover over a name to see which it is.

**The system's own.** Time sync, updates, certificate checks, connectivity checks and
telemetry are folded away (**show the system's own**). Something counts as the system's when
every process behind it is a known system one, or, when the processes aren't traced, when its
name is a known system host. The list is `recipes/netwatch/system.toml`, and a project adds
its own with [`[network] system`](projects.md#network). A project's own processes are never
the system's.

Watching starts when the tab is first opened. It stops when the VM stops, or after 15 minutes
in which nothing asked about it (the tab closed, a check run over); opening the tab again starts
it again. QEMU writes the
start of each packet (one frame, 1514 bytes) to a file under the instance's `net/` folder,
which wjtest reads, sums up and removes as it goes. Only the counts and names are kept.

On a machine whose [network is blocked](machines.md#network-access), watching starts at boot,
so the tab also shows what the guest tried early on and got no answer to. QEMU's DHCP gives a
blocked guest no default route and no DNS server, though, so most programs give up inside the
guest without sending anything. What shows up there is traffic on the local subnet: this
computer (10.0.2.2), DHCP, mDNS and LLMNR.

**Record packets…** writes whole packets to a pcap file (for Wireshark or tcpdump) until it is
stopped or the VM stops. Recordings stay in `net/` with the instance, to download or delete
from the tab. Only recording keeps packet contents, and only when requested.

**macOS VMs** (Virtualization.framework) have the Network tab while their machine's
[network is blocked](machines.md#network-access): their network card is then wjtest's, so it sees
everything the guest sends. On Apple's NAT (the network allowed) wjtest can't see the traffic, and the tab says so.

### The Ports tab

A program in a VM is reached from this computer through a port opened here. The tab lists the
VM's ports, each with a switch that opens and closes it while the VM runs. Closing one ends its
connections. **Listening in the VM** offers the ports programs listen on there (the system's own
left out); any other is typed in.

- **How it works:** SSH carries each connection to the VM's own `127.0.0.1`, so a program that
  listens on that address alone is reached too. The machine's network may be blocked. TCP only.
- **On this computer** the port has the same number, or the next free one (a port below 1024 has
  8000 added: 80 becomes 8080). Another can be typed in.
- **The list is the VM's.** The ports that are on open again at its next start, and after wjtestd
  restarts. A copy of the VM on another computer starts without any.
- **An open port counts as use:** a leased VM isn't stopped for being idle while one is open.
- **A VM on another computer** has the tab too, for its lease's holder. Its ports open on the computer
  whose UI is used, through the connection to the other one, and the list is kept there. The other
  computer needs no particular version.
- **Share on the network** (off by default) opens them on every IPv4 address of this computer
  instead of `127.0.0.1` alone. Whoever reaches this computer then reaches them, without a
  password. A firewall here still applies: wjtest names an active ufw or firewalld, and leaves its
  rules alone.
- **Paired browsers:** a device paired with [the web UI on the local network](sharing.md#the-ui-on-the-local-network) sends its
  pairing cookie to any HTTPS port of the same address, so on such a device shared ports are for
  plain HTTP, or for VMs whose programs are trusted.
- Ports given at the VM's start (`vm up --forwards`, [the workbench](workbench.md)) are listed
  too. They reach the VM's network card, not its `127.0.0.1`, and change at its next start.

The tab is there for whoever may use the VM's terminal. A
[container's page](containers.md#a-containers-ports) has one as well. AI agents need the `change`
permission, and `admin` to share on the network. From the command line:

```sh
wjtest vm port debian-13-xfce/dbg                 # its ports, and what listens in it
wjtest vm port debian-13-xfce/dbg add 9876        # or: add 9876 19876
wjtest vm port debian-13-xfce/dbg off 9876        # on, rm
wjtest vm port debian-13-xfce/dbg network on
wjtest vm port lab1/debian-13-xfce/dbg add 9876   # a VM on another computer, opened here
```

## Where VMs keep their files

```
~/.local/share/wjtest/instances/<machine>/<name>/
├── disk.qcow2        its overlay (backed by a layer)
├── instance.json     what it was made on, its owner, its lifetime
├── ports.json        its ports opened on this computer
├── qmp.sock          QEMU's control socket
├── vnc.sock          QEMU's screen (relayed to the UI)
├── console.log       the serial console
├── net/              the Network tab's watch file (while watched) and pcap recordings
├── OVMF_VARS.fd      its UEFI variables
└── tpm/              Windows' TPM state
```

QEMU's VNC and control sockets are Unix sockets, and each VM's SSH is forwarded to a port on
`127.0.0.1` only. Nothing of a VM listens on the network, except ports
[shared there](#the-ports-tab).
