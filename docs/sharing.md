# Sharing and nodes

Every computer running wjtest is a **node**. Any node can share its machines with other
people, and machines on other people's nodes can be used as if they were local: the CLI and
the UI work the same, with the node's name in front of the ref.

```sh
wjtest lease lab1/ubuntu-24.04-gnome            # -> lab1/ubuntu-24.04-gnome/l-1a2b3c
wjtest deploy lab1/ubuntu-24.04-gnome/l-1a2b3c  # SSH, rsync and scp go through the relay
wjtest check lab1/ubuntu-24.04-gnome/l-1a2b3c   # the results come back into the project
wjtest release lab1/l-1a2b3c
```

## How it works

The CLI and the browser only ever talk to the local daemon. For a machine on another node,
the local daemon forwards the request to that node's daemon, over one TLS connection on which
both sides prove who they are with certificates. Screens, logs and SSH travel the same way:

```
the CLI / browser ──► local wjtestd ══ TLS, both ends authenticated ══► node's wjtestd ──► VM
```

- There are no passwords. Each daemon has its own key and certificate, made on first start.
  A node knows a computer by its daemon's certificate, and the computer knows the node by its certificate's
  fingerprint, which pairing delivers and checks.
- The project's source goes straight into the leased VM, through the relay. The node
  keeps no copy of it outside that VM, and the results come straight back. Nothing about
  the runs is stored on the node beyond the hold (who, what label).
- Project layers for a node's machine are built on that node, in a leased VM, then saved
  there.

## Sharing machines

The **Lab** shows the computers of the lab: above, the computers that use this one, with what
each may do; below, the nodes it uses; and requests to pair waiting for an answer, with their
6-digit codes ([The web UI](web-ui.md#lab)).

![The Lab: the computers using this one, this computer, and its nodes](images/lab.png)

In the UI: **Lab** › **Allow remote access**. Or:

```sh
wjtest share on             # listen on port 7311 for paired computers
wjtest share status
wjtest share off            # nobody else can connect; paired computers keep their access for later
```

This sets `listen` in `[node]` of `config.toml`. Computers paired with this one connect from
then on. To pair a new one, make this computer visible first.

### Pairing

Pairing works like Bluetooth: the computer to be used is made **visible** for a while, the
computer that wants to use it finds it and asks, and it's allowed there once both show the same
6-digit code.

```
  this computer                                           the node
  ─────────────                                           ────────
                                                          wjtest share visible   (10 minutes)
  wjtest scan ─────────── who's visible? (UDP 7312) ───►  ◄─ answers while visible
  wjtest pair lab1.local ─ request (TLS, port 7312) ───►  wjtest paired
     code: 482 913                                          code: 482 913   ◄─ compare them
                                                          wjtest paired allow <id>
  node added ◄─────────────────── allowed ─────────────── (test, or --control); not visible any more
  from now on: TLS on port 7311, both certificates checked
```

```sh
# on the node (or its Lab › Make visible; or from a computer with control of it: --node N)
wjtest share visible             # for 10 minutes; wjtest share visible 30m, or off

# on this computer (or Lab › Add a computer, which lists the visible computers)
wjtest scan                      # the computers visible on this network
wjtest pair lab1.local           # asks it; shows a 6-digit verification code

# on the node (or its Lab, which shows the request at the top, or a prompt on any page)
wjtest paired                    # requests waiting, each with its code
wjtest paired allow <id>         # after comparing the code: it may test
wjtest paired allow <id> --control   # it may manage the node too
wjtest paired deny <id>
```

- **Visible** turns remote access on if it's off. It ends by itself (10 minutes by default, an
  hour at most), when it's stopped, or once a computer is paired. Only while it lasts does the
  node take requests to pair; its pairing port (7312) is open only while something needs it:
  visible, a pairing code not yet used, or an answer not yet collected. Computers paired
  already connect whether it's visible or not.
- **A scan** asks over UDP on port 7312: a broadcast, and each address of the networks this
  computer is on (up to a /22) one by one, so that a firewall here (ufw, Windows Firewall) lets
  the answers in and a network that drops broadcasts is covered. Only a visible computer
  answers, with its name, addresses, ports, version and certificate's fingerprint; a node
  behind a firewall of its own needs UDP 7312 let in. A computer on another subnet or behind a
  VPN is paired by its address instead. Picked from a scan, the request goes only to a pairing
  port presenting the certificate the scan heard.
- **The code**: both sides show the same code, made from both certificates' fingerprints;
  something in between would make them differ, and so would a forged answer to a scan. The local
  daemon adds the node when it hears the answer. A request waits 30 minutes.
- **Paired there already** (the node removed on this computer only): asking again adds it back
  at once, without a new answer there; its first connection, over mutual TLS, shows this
  computer still holds the certificate it paired with.

For a computer that can't wait for an answer, or for scripts, the node can make a **pairing
code** instead, which pairs at once, visible or not:

```sh
wjtest paired code [--control]   # on the node: a one-time code, valid 15 minutes
wjtest pair wjtest-pair:...      # on this computer
```

The code carries the node's address, its certificate's fingerprint and a one-time secret. The
pairing port checks the secret, and the local daemon checks the node's certificate against the
fingerprint before sending anything.

### Test and control

The node decides, at any time, what each paired computer may do:

- **Test**: lease and use its machines: VMs, containers, their screens and files.
- **Control**: manage it too: machines, images, storage, other computers' leases, pairings and
  updates. Control includes test.
- Neither: the computer stays paired but **paused**, and is told so.

```
                     paused     test      control
  lease, use VMs       ✗         ✓          ✓
  screens, files       ✗         ✓          ✓
  machines, images     ✗         ✗          ✓
  others' leases       ✗         ✗          ✓
  pairings, updates    ✗         ✗          ✓
```

```sh
wjtest paired set mac1 --control         # or --no-control, --test, --no-test
wjtest paired rename mac1 studio-mac
wjtest paired unpair mac1                # cut off at once, open connections too
```

In the UI, the Lab lists the paired computers with a Test and a Control switch each.
A computer with control of a node can do all of this from its own UI (the node's card in the
Lab, or **Its lab**), or with `--node N` on `paired`. It's asked first before taking its own
control away. Its AI agents also go by its allowances on the node (see
[A whole lab](agents.md#a-whole-lab)).

Each paired computer may have up to 3 leased VMs at once, and, without control, 3 kept VMs and
50 GiB of kept VMs and saved layers. Settings › System › Limits sets these defaults; **Limits…**
on a computer's row in the Lab (or `wjtest paired set mac1 --vms 6`, `--kept`,
`--kept-gb`, `default` to clear) gives one computer its own. This computer's own user has no
VM count limit: memory and slots decide.

An engine can also be kept off the network altogether: its **Remote access** switch, beside the
title of its page on Machines (or `[engines]` in config.toml), leaves it to this computer's
own user, regardless of the access a paired computer has.

A computer is paired under its own name (its `[node] name`, or its host name), so leases and
VMs it makes on the node carry that name. The Lab shows, for each node,
what it lets this computer do.

## Using other nodes

```sh
wjtest node list                 # the nodes this computer uses, each checked
wjtest node rm lab1
wjtest leases                    # this computer's leases, here and there
```

- Refs on a node start with its name: `lab1/alma-10-gnome` is a machine there,
  `lab1/alma-10-gnome/l-ab12` a leased VM. These work: `lease`, `release`, `extend`,
  `deploy`, `check`, `task`, `ssh`, `cp`, `shot`, `prepare`, `run --on`, `vm
  up|down|kill|reset|discard|create|update|rm`.
- A project's `[targets]` can name node machines, so `wjtest test` covers them.
- In the UI, the node has its own group in the Machines sidebar, and Running, Start, Activity and Errors include it.
- In the Lab, a node this computer has control of has **Restart wjtest…** in its
  menu: its wjtestd starts again with the code installed there (after an update), and its tray
  and desktop widget too ([The daemon](daemon.md#restarting-it)).
- Containers run where the CLI is; they aren't leased on other nodes. A [group](groups.md#several-computers)
  can have some of its containers on computers this one has control of.
- A node's physical machines are for that computer's own users, and for the paired computers
  it shares one with (`wjtest physical share <machine> <computer>...` there; see
  [Physical machines](physical-machines.md#sharing-one-through-a-node)).

### What a paired computer may do on a node

| | Test | The lease's holder | Control |
|---|---|---|---|
| Lease, watch screens read-only, see who holds what | ✓ | ✓ | ✓ |
| Hold, SSH to, type into, save a layer from an instance | | ✓ | |
| Stop, reset, release, extend a lease | | ✓ | ✓ |
| Manage images, machines, containers, layers, pairings | | | ✓ |

The holder can hand input on an instance's screen to someone else ("pair") and take it back;
the lease stays theirs. A VM without a lease (a kept one) belongs to whoever made it.

Layers are shared on a node: any paired computer can start a VM on any layer, another's saved
layer included, and so can look at its files in the file browser. Only a saved layer's owner
(or a computer with control) changes or deletes it. A VM's own disk and a diff of disks are
private to its owner and computers with control. Don't save a layer with secrets in it on a shared node.

Requests from other computers run as that computer: its leases, holds and jobs. Its
environment is ignored, so its VMs run headless and quiet on the node. Computers without
control can keep at most 3 VMs and 50 GiB of kept VMs and saved layers, unless the node says
otherwise ([Test and control](#test-and-control)).

### Giving a node images

A node needs a machine's image before it can lease it. Instead of building it there (an hour
and a 5 GB download for Windows), a computer with control of the node can copy one built here:

```sh
wjtest image push lab1 debian-13-xfce                      # the current version
wjtest image push lab1 windows11 --version 20261126.2      # another one
wjtest image push lab1 debian-13-xfce --abort              # throw away an unfinished push
```

- What goes: the image version's base and setup layers and their records, and the machine's
  definition if the node doesn't have it (its blueprint must be there). Project layers are
  built on the node when first used.
- It goes through wjtestd's link to the node, compressed and skipping holes in sparse files.
  If it stops (Ctrl+C, a dropped link), the same command carries on from where it stopped.
- The node checks every file's SHA-256 before the version goes into place.
- The version becomes current there if it's newer than the node's current one, or the node has
  none. `--current` and `--not-current` decide it explicitly.
- If the node has a same-named machine of another blueprint, system or CPU, the push is refused.

The image's setup layer trusts this computer's guest SSH key, so the key goes too. A node
with no key of its own, or with no images yet, takes it as its own. If the node's own images
trust a different key, the node keeps the image's key beside its own: the image records which
it trusts, and wjtest offers that key first to its VMs (and the node's keys to its users' SSH
through the relay). Copied on from there, the image takes that key with it. `--replace-key`
makes the image's key the node's own instead; the old one is kept beside it, renamed, and the
node's own images stop letting wjtest in until they're rebuilt. Every computer
paired with the node can fetch its guest key for SSH through the relay, so only push to nodes
whose paired computers are trusted with SSH into the node's guests.

### Copying layers, VMs and Docker images

`wjtest copy` copies any of these, between this computer and its nodes, either way, or from
one node to another:

```sh
wjtest copy image debian-13-xfce --to lab1                  # what image push does
wjtest image pull lab1 windows11                            # lab1's current windows11 image, here
wjtest copy layer debian-13-xfce/mybuild --to lab1          # a saved (or project, environment) layer
wjtest copy vm macos-15/work --from mac1 --to mac2 --as work2   # a kept VM, node to node
wjtest copy docker 3f2a9c1e0b7d --to lab1                   # a Docker tools layer or saved container
```

In the web UI, **Copy to…** in the menu of an image version, a layer, a stopped kept VM, a Docker
tools layer or a saved container does the same, as a job (Activity).

- `--from` and `--to` take a node's name or `here`; the one left out is this computer. This
  computer must have control of each node involved.
- What it stands on goes first where the other side lacks it: a layer's image and the layers
  under it, a VM's layer. A unit the other side has under the same name only counts if its disk
  is the same (two computers that each built `20261126` have different images): otherwise the
  copy is refused.
- A VM must be stopped (and not suspended), and only kept VMs are copied. Where it lands it's
  kept and belongs to this computer; a VM of that name there refuses the copy (`--as` names it otherwise). Its
  logs, forwarded ports and lab connections stay behind.
- Node to node, the bytes pass through this computer (read from one, written to the other); none
  are kept here.
- macOS images, layers and VMs go between Apple silicon Macs. Their disks are clones of the one
  under them, so only the blocks that differ from it are sent; the other Mac clones its own copy
  and writes those into it.
- Docker: `docker save` of the layer and the images under it down to its setup, one archive,
  loaded on the other side. Its records (what tools it has, saved containers' names) come too;
  which runs used it doesn't. The other side must have the Docker target. A CPU other than its
  engine's is said: the image runs emulated, if at all.
- Resumable and checked as image push is. `--abort` throws an unfinished copy away;
  `--no-compress` sends the bytes as they are.

## Where tests run

A target can name its computer, or be placed automatically.

```sh
wjtest lease mac1/macos-15          # pinned to mac1
wjtest lease macos-15 --node mac1   # the same
wjtest lease macos-15               # this computer
wjtest lease macos-15 --auto        # the first computer, in the preferred order, that can run it now
wjtest test --auto
```

```
  wjtest lease macos-15 --auto
     preferred order:   local ──► mac1 ──► mac2
                          │         │
                 not built here   built, native, memory free ✓  ──► leased on mac1
```

With `--auto` (or `[placement] auto = true` in `config.toml`, to make it the default), the
candidates are this computer and the remote ones, in the preferred order. The first where
the machine is built, runs natively (unless `--emulated`) and can start now (memory, slots,
this computer's lease limit, nobody queued) is chosen. If none can start now, it's the first where it
runs, and the lease queues there. A same-named machine of another blueprint, desktop or CPU
is never a candidate, and nothing is built automatically.

```sh
wjtest locations                    # this computer and the remote ones: free memory, slots, what's built
wjtest locations macos-15 --json
wjtest locations order mac1 local   # set the preferred order (`local` is this computer)
wjtest where macos-15               # where it would land now, and why the others were skipped
```

## Setting up a dedicated node

Any computer can share by turning sharing on. `node install` is for one that shares
unattended: it runs wjtestd from boot as a service user of its own.

```sh
sudo wjtest node install --print     # what it would do
sudo wjtest node install             # a system service as the user wjtest, data in /var/lib/wjtest
```

| Option | Meaning |
|---|---|
| `--listen ADDR` | The network address (default `0.0.0.0:7311`). |
| `--name N` | The node's name in pairing codes (default: the host name). |
| `--enrol-port N` | The pairing port (default 7312). |
| `--set KEY=VALUE` | More `[node]` settings. |

It prints how to pair the first computer with control of it. On a Mac it also sets up automatic login, no
sleep and the firewall (see [macOS](macos.md#a-mac-as-a-shared-node)).

`wjtest doctor` on a node also lists everything listening on the network, and warns about
anything that isn't wjtest's or loopback.

`wjtest cert rotate` makes a new key and certificate for this computer. It has to pair again
with every node, and every computer paired with it has to pair again too.

## Updating a node

A computer with control of a node can send it new wjtest code: the version that computer
runs.

```sh
wjtest node update <node>          # sent, checked there, switched to when nothing runs there
wjtest node update <node> --now    # switched to at once, stopping what runs there
```

In the UI, a node's menu in the Lab has **Update wjtest…**. A node whose
code isn't this computer's is marked there: **not 1.3.0** for another version, **other code**
for the same version with other files (a development checkout's version stays the same while
its files change). **Update all** at the top of the page, shown while any node this computer
has control of is out of date, sends this computer's wjtest to each of them; each row follows
its own update.

The code is told by its code id, in `GET /info` as `code`: 12 hex digits of a sha256 of the
package's files an update carries (their paths and contents, without compiled files) and the
PROJECT.txt the install reads. It's the code on disk, not what a running daemon loaded: a node
edited since its daemon last started has the new code's id.

What happens:

```
  pack (~1 MB) ──► send ──► node stages it ──► does it start? ──no──► refused, nothing changed
                                                   │ yes
                                     wait until nothing runs there
                                                   │
                                     switch, restart the daemon ──► up within 2 min?
                                                                       │ no
                                                                  old code put back
```

1. **This computer packs its own wjtest package** (the directory wjtest runs from) and its
   version file, and sends them to the node. It's about 1 MB.
2. **The node stages it** beside its own package and checks that it starts. A separate Python
   process imports the new code's command line and daemon. If that fails, for example a new
   dependency isn't installed there, the node refuses and says what's missing. Nothing has
   changed yet.
3. **It switches when nothing runs there:** no jobs, no leased machines. The update waits
   until then, and `wjtest node update` says what it's waiting for. Then the new package
   takes the place of the old one and the daemon starts again in place, as **Restart
   wjtest…** does. That keeps it in the same service and, on a Mac, in the node user's
   desktop session.
4. **If the new daemon doesn't come up** within two minutes, the old code is put back, and
   the service manager's next start runs it. `wjtest node update` and the UI say so.

It works whether the node runs an installed package or an editable checkout: what's replaced
is the directory wjtest is imported from. That directory, and the one around it, must be
writable by the user the node's daemon runs as.
- **Shared checkout:** if the install is in a checkout another user of the same group syncs
  into, as a developer's might be, the new code keeps that group and stays writable by it.
- **New dependencies aren't installed:** install them on the node by hand. The check in step
  2 names what's missing.

`[node] updates = "off"` in the node's `config.toml` refuses updates. The default lets
computers with control send them.

## The host's own screen

The UI's **Screen** page shows a computer's own desktop: wjtestd relays the computer's VNC
server (`127.0.0.1:5900` by default) to the browser, as it relays a VM's screen.

```sh
wjtest screen status
wjtest screen password <pw>      # give wjtestd the VNC server's password (or - to read stdin)
wjtest screen password --clear
wjtest screen policy admins|users|off
```

| Who | May |
|---|---|
| This computer's own user | type and click, always |
| Whoever holds the host lease (**Take control**) | type and click; the lease is exclusive, queued and timed like a VM's |
| Computers with control | watch, and take the lease for input |
| Other paired computers | nothing; with `policy users` they may take the lease too |

The policy is `[node] host_screen`, and the VNC server's address `[node] host_screen_vnc`.
On a Mac, `node install --screen` turns on Screen Sharing with a password wjtestd holds, and
a `pf` rule so it's reachable only through wjtestd.

## A shell on a node

```sh
wjtest term --on pi                      # a shell on the computer pi itself
wjtest term --on pi -- uptime            # a command there; its exit code is wjtest's
wjtest term --on node:pi                 # the node, said outright
cd ~/code/notes
wjtest term --on pi --map                # with this folder, mapped there
wjtest term --on pi --copy               # with a copy of it, removed after
```

If a node has the name of something on this computer (a Docker target, a machine, an alias),
a bare name is refused rather than guessed, and the message lists each meaning with the
prefix that picks it: `node:` for the node, `vm:` for a machine or an alias of one (or of a
VM's environment), `docker:` for a target or an alias of one (or of a container layer).

It's the terminal the node's UI opens, relayed by the local wjtestd: a login shell as the node's
wjtestd user, in its home, with no SSH or key. It's for computers with control of the node, and off for everyone
with `[node] host_terminal = "off"` there. Nothing is leased.

No folder goes along unless asked. With `--map`, the shell starts in this folder, mapped
on the node: what changes there changes here. sshfs on the node mounts it in passive mode,
its SFTP carried by the terminal's own wjtestd connection and served here by wjtest
(that folder only), so no port opens on either computer. The node needs sshfs (`sudo apt
install sshfs`, or its package manager's); without it, wjtest says so. A node installed as a
service (`wjtest node install`) runs wjtestd without new privileges (`NoNewPrivileges=yes`), and
FUSE's setuid `fusermount` can't mount there: on such a node `--map` says so, and `--copy` is
the way. `--copy` copies
the folder instead (git's files, as a run sends them), and the copy is removed when the shell
ends. Either way, paths the project's `[project] exclude` names (a signing key) aren't there at
all. It
doesn't open on this computer itself, and running a command needs the node's wjtestd to be as
new as this computer's (`wjtest node update`). AI agents need the `screen` permission for it, as for the
host's screen.

## The UI on the local network

Open the UI from a phone or another computer on the same network, with nothing installed
there:

```sh
wjtest lan on [--port 7314]      # HTTPS on every address of this computer
wjtest pair                      # a one-time QR code, valid 10 minutes
wjtest lan status | off
```

Or **Lab** › **Browsers** › **Pair a browser…**. Scan the code with the phone: it opens the UI
and pairs. The code is in the link's fragment, which browsers never send over the network; the
page claims it, and the browser gets its own token in a secure, HttpOnly cookie. Each browser
asks once whether to trust the daemon's certificate.

Each paired browser is listed with its name, when it paired and was last seen, and from where,
and can be revoked. A request without a paired browser's cookie gets only the page, which
explains how to pair.
