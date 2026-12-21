# The workbench

The workbench is for debugging and experimenting. Start a named VM on any layer of a
machine, change it by hand, and keep the result as a new layer to come back to or branch
from. The layers below never change, so this is always safe: a change makes a new branch, it
never edits a disk that something else stands on.

```
  base ── setup ──┬── myapp-ed20bdcad52a (project layer) ── dbg (named VM) ─► save-layer "bug-123"
                  │                                                              │
                  │                                         bug-123 ──┬── VM "try-fix-a"
                  │                                                   └── VM "try-fix-b"
                  └── look (read-only VM: nothing kept)
```

## VMs on any layer

```sh
wjtest vm up debian-13-xfce/dbg --on myapp-ed20bdcad52a --keep   # a kept VM on a project's layer
wjtest vm up debian-13-xfce/look --on setup --read-only          # keeps nothing at all
wjtest vm up debian-13-xfce/try --on base                        # temporary, on the bare OS
```

`<machine>/<name>` is the VM's name: lowercase letters, digits and `-`. `--on` names the layer
to start on:

| Layer | Means |
|---|---|
| `base`, `setup` | The current image's base or setup layer. |
| `base@<version>`, `setup@<version>` | An older version's. |
| `<project>-<hash>` | A project layer, by its key (`wjtest layer list` shows them). |
| `<name>` | A saved layer. |

What the VM writes lasts as long as chosen:

| Lifetime | Option | What happens to its writes | Ends |
|---|---|---|---|
| **Read-only** | `--read-only` | Nothing is kept: QEMU writes to a temporary file in `/var/tmp`. | When the VM stops. |
| **Temporary** | (default) | Its own overlay, like a lease. | Released, or after the idle or maximum time. |
| **Kept** | `--keep` | Its own overlay, until deleted. | `vm discard`. |

```sh
wjtest vm keep debian-13-xfce/dbg on      # keep a temporary VM
wjtest vm keep debian-13-xfce/dbg off     # make a kept one temporary again
```

A running workbench VM counts against the computer's memory like a lease, and waits in the
same queue when there isn't enough.

More ports from this computer into the VM, besides its SSH, with `--forwards`, on 127.0.0.1
here (host ports 1024 and up). On an existing VM they replace its forwards from its next
start, so stop it first:

```sh
wjtest vm up debian-13-xfce/dbg --on setup --keep --forwards 8080:80   # made with one
wjtest vm down debian-13-xfce/dbg
wjtest vm up debian-13-xfce/dbg --forwards 8080:80,5432:5432           # from now on, two
```

Forwards are for the computer's own users, not for someone using it as a node. To open and close
ports while the VM runs, or to reach a program on the VM's own `127.0.0.1`, see
[the Ports tab](vms.md#the-ports-tab).

In the UI, every disk in a machine's tree has **Start VM…**. It takes a name, a lifetime
and memory. VMs start headless, watched in the browser, where the screen can be popped out
into its own window or made full screen. Tick **Open in a separate window on this desktop**
for a native window instead, with smoother graphics and sound. That choice is only offered
on the computer the browser runs on, and the browser remembers it.

## Saved layers

Turn what a VM wrote into a layer that other VMs can start from.

```sh
wjtest vm save-layer debian-13-xfce/dbg with-fix --note "libfoo 2.3 by hand"
wjtest vm save-layer debian-13-xfce/dbg with-fix --continue   # and start the VM again on it
wjtest vm up debian-13-xfce/dbg2 --on with-fix                # another VM on it
wjtest lease debian-13-xfce --on with-fix                     # a project's lease on it
```

`save-layer` shuts the VM down cleanly, then moves its overlay into the layers directory as
the new layer. The UEFI variables and TPM state go with it. `--continue` starts a VM of the
same name on the new layer straight away.

### Checkpoints: saving a running VM

```sh
wjtest vm checkpoint debian-13-xfce/dbg before-fix --note "as found"
```

A checkpoint freezes what a running VM has written so far into a saved layer, and the VM
carries on. Take a series of them to have points to return to. Around the switch, wjtest
freezes the guest's file systems over SSH (`fsfreeze`), so the layer is consistent. When it
can't (Windows, or no SSH), the layer records that it is "as after a power cut", which is
usually fine for debugging.

### Managing saved layers

```sh
wjtest layer list [<machine>]                           # project and saved layers
wjtest layer note debian-13-xfce with-fix "libfoo 2.3"  # describe it
wjtest layer expires debian-13-xfce with-fix 2026-12-31 # or: never
wjtest layer rm debian-13-xfce with-fix [--with]        # --with: the stopped VMs and layers on it too
```

- Saved layers record their owner, note, the VM and time they came from, and how they were
  saved. The UI tags them **SAVED**.
- A project never picks up a saved layer by itself (saved layers match no project key). Use
  one by naming it: `lease --on <name>`.
- `image gc` leaves saved layers, and what they stand on, alone unless their expiry has
  passed.
- A saved layer can't be deleted while something stands on it, unless `--with` is used.
- A saved layer's name can't look like a project layer's key (`<project>-<12 hex digits>`).

In the UI, VMs have **Save as layer…** (with "start it again on the new layer" ticked) and
**Checkpoint…** while running; saved layers have **Settings…** and **Delete**.

### A disk's settings

Clicking a disk in a machine's tree opens its details in tabs: **Overview**, **Files**
(browse, diff, compare, export), **Settings**, **Packages** and **Log**. In **Settings**:

- **Label**: a name to show beside its real one, on any base, setup, project or saved layer.
  The real name stays as it is.
- **Network** (inherit, on or off): for the VMs started on that disk, and on whatever is
  saved on it. A VM takes the setting from the nearest disk under it that sets one, else from
  its machine (**Hardware…**). The order is machine, then base, then setup, then the layers
  above them. It applies from each VM's next start.
- **Name**, **Note** and **Expires**, for a saved layer only. A new name moves the layer. The
  VMs and layers made directly on it get their backing file and records updated. The rename
  is refused while a VM on it runs, a layer on it is being built, or a lease is waiting to
  start on it. Scripts that name the old layer need the new name.

## Looking inside disks

Any disk in a machine's tree can be looked into without booting it, read-only. This needs
libguestfs (`sudo apt install guestfs-tools libguestfs-tools`).

```sh
wjtest disk ls debian-13-xfce with-fix /etc              # a directory
wjtest disk cat debian-13-xfce with-fix /etc/hostname    # a file
wjtest disk get debian-13-xfce with-fix /etc/apt         # a folder as apt.zip (a file as it is)
wjtest disk diff debian-13-xfce with-fix                 # what it changed against its parent
wjtest disk diff debian-13-xfce myapp-<new> myapp-<old>  # any two disks
wjtest disk diff debian-13-xfce with-fix --files         # files only, no package comparison
wjtest disk export debian-13-xfce with-fix -o fix.qcow2 --compress   # one standalone qcow2
```

`<disk>` is a layer (as for `--on`), or `vm:<name>` for a VM's own disk.

- **Files:** a listing, or a file's contents. The UI's file browser does the same (**Browse
  files** on any disk, image or running container) and downloads the folder shown as a
  `.zip`. The first listing of a disk takes a couple of seconds; wjtestd keeps the disk open
  for a few minutes so later listings are fast.
- **Diff:** files added, changed and removed, packages added, removed and upgraded, and
  where the added space went. It runs as a job: about 20 seconds for a layer against its
  parent, about a minute between unrelated disks.
- **Export:** the disk and everything below it as one qcow2 file, to hand to someone or
  attach to a bug report. It runs as a job; Settings › Storage lists finished exports. The
  UEFI variables aren't in it, so it boots with fresh ones.
- A VM's own disk can be looked into only while the VM is stopped. A checkpoint of a running
  VM can be looked into at once. Layers can always be read, even while VMs run on them.

In the UI these are in a disk's details (click its name): **Browse files**, **Diff with
parent**, **Compare** with another disk, **Export…**.

## On a shared node

On a node used by several people:

- A VM's name starts with its owner's name (`alice-dbg`), and a saved layer's with the owner
  and a dot (`alice.my-fix`).
- Only the owner (or a computer with control) can save, discard or delete their VMs and saved layers.
- A VM's disk is its owner's to look into; layers are everyone's to read.
- Paired computers without control can keep at most 3 VMs and 50 GiB of kept VMs and saved
  layers, unless the node sets other limits (Settings › System › Limits, or per computer on
  Lab).
