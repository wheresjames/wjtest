# Security

This page describes what wjtest protects, how it does it, and what it leaves to the user.

## The model

**The network is not trusted.** A compromised device on the same network or VPN must not be
able to read wjtest's traffic, reach any API, watch screens, or get at project code on a
node. wjtest does its own encryption and authentication, so it works the same on a plain
LAN, a VPN or the internet. A VPN is still a good extra layer, but nothing relies on it.

**Computers paired with a node are trusted** with what the instances they lease hold. wjtest
doesn't defend team members on the same node against each other.

**Tests are code that runs on the system.** In a VM or container, they're contained by it. On a physical
machine they run as its account, with everything that account may do (see
[Physical machines](physical-machines.md#it-is-not-a-sandbox)).

Where the lines are drawn:

```
  ┌─ this computer ──────────────────────┐            ┌─ a node ─────────────────────┐
  │ CLI, tray ── Unix socket (0600) ──┐  │            │                              │
  │ browser ── 127.0.0.1, same user ──┤  │  TLS 1.3,  │  wjtestd ── paired certs     │
  │ AI agent ── same, with its rules ─┤  │  certs on  │     │        only            │
  │                                   ▼  │  both ends │     ▼                        │
  │                               wjtestd ═══════════════► VMs, containers           │
  │                              (identity key)        │   (guest SSH, VNC on        │
  └──────────────────────────────────────┘            │    127.0.0.1 / Unix sockets) │
        untrusted network in between: ───────────────  └──────────────────────────────┘
        sees only TLS, can't pair without the code
```

## Identities

- On first start, every daemon makes an **ECDSA P-256 key** and a **self-signed certificate**
  (valid 10 years), stored `0600` in `~/.local/share/wjtest/identity/`. `wjtest cert rotate`
  makes new ones.
- There is **no certificate authority**. Each side pins the other's certificate, like SSH's
  `known_hosts` and `authorized_keys`: the local daemon pins the node's fingerprint, delivered by
  pairing, and the node keeps a table of paired computers' certificates

- Pairing never trusts on first use blindly: a pairing code carries the node's fingerprint,
  and a pairing request shows a 6-digit code made from both fingerprints on both screens, to
  be compared before it's allowed. Something in between shows each side a certificate of its
  own, so the codes differ.
- The certificate *is* the computer's identity on that node: leases, holds, history, limits.
  There are no passwords or bearer tokens to leak.

## Transport

- **TLS 1.3 only, with client certificates required** on the network port. The node trusts
  only paired computers' certificates; the local daemon trusts only the pinned node certificate, and
  ignores host names (the fingerprint is the identity).
- A computer that isn't paired fails the TLS handshake. It never reaches HTTP,
  so all it can talk to is the TLS stack.
- **Pairing never weakens the main port.** It happens on a separate port (7312), open while
  remote access is on. It accepts only a pairing code's secret (32 random bytes, used once,
  valid 15 minutes, attempts rate-limited) and pairing requests, which carry a certificate
  and a name, grant nothing until allowed on the node, and are limited (3 waiting per
  address, 20 in all, 30 minutes each).
- **One port carries everything else**: the API, events, screens, SSH relays, source and
  results. QEMU's screen and control sockets are Unix sockets; guests' SSH and containers'
  VNC listen on `127.0.0.1` only. A container's VNC also has a random password, so other users
  of the same computer can't watch or drive it. wjtestd logs in for the browser, and
  `wjtest test --watch` hands the password to the VNC viewer it opens.
- **Unpairing** a computer (`paired unpair`) reloads the trust list and drops its open
  connections at once. Pausing it (both switches off) keeps it paired, but it can only ask
  what it may do.

## This computer

The local daemon holds the key that opens every node it's enrolled on, so its local doors
are kept shut:

- The CLI and the tray use a **Unix socket** only the current user can open (`0600`, in a `0700`
  directory).
- The UI on `127.0.0.1` opens **without signing in for the same user**: the daemon looks up
  which user's program each connection comes from (Linux `/proc/net/tcp`, macOS `lsof`,
  Windows the TCP table and the process's owner) and lets in programs of the user it runs as,
  the same trust its Unix socket gives. Another user's program on the computer is refused.
- Web pages can't use it: the daemon checks `Host` (no DNS rebinding) and `Origin`, sends no
  CORS headers, and refuses API requests a browser marks as coming from another page
  (`Sec-Fetch-Site` other than `same-origin` or `none`). A page on another `127.0.0.1` port,
  such as a guest's web app under test, is "same-site" there, and refused. No cookie is used,
  since one for `127.0.0.1` would go to those ports too.
- Where the daemon can't tell whose a connection is, `wjtest ui` and the tray open the UI
  with a one-time code (a minute, used once) that the page trades for a session token, kept in
  the browser's storage and sent as a header. A session ends after 30 days unused;
  `wjtest ui --sign-out` ends them all.
- The UI on the local network (off by default) needs a paired device's cookie; see
  [Sharing](sharing.md#the-ui-on-the-local-network). A browser sends that cookie to every HTTPS
  port of the same address, a VM's port [shared on the network](vms.md#the-ports-tab) included.
- A compromised computer is a compromised user: it can do whatever that user could do on
  their nodes. The answer is revocation, on each node.

## Authorization on a node

| | Who |
|---|---|
| Lease, watch read-only, see who holds what | computers with test |
| Hold, SSH relay, input, save as layer | the lease's holder only |
| Stop, reset, release, extend | the holder, and computers with control |
| Images, machines, layers' deletion, containers, parts of groups and networks, generic jobs, storage, pairings, stopping the daemon | computers with control |

- Test and control are switches the node sets for each paired computer, at any time (control
  includes test). The node's own user (its UI, its Unix socket) may do everything.
- A VM without a lease belongs to whoever made it (and computers with control).
- Other computers' environments are ignored: their VMs get no window or sound on the node.
- A node's own list of nodes isn't offered on the network, so access never chains.
- A node's physical machines are for its own users only.
- A computer with control can lease a VM onto its own [network](networks.md#vms-on-other-computers), never onto
  one of the node's or of another computer's. Commands sent through a network's part reach only the VMs on it.
- A pinned terminal of a VM or container shows to everyone who may open one there, with what was
  typed and printed in it. An AI agent is given only those it opened.
- A shell on the node itself (the UI's Terminal tab, `GET /host/terminal`) is for computers
  with control only, never for devices paired over the network, and is logged. `[node] host_terminal =
  "off"` turns it off. It runs as the user the node's wjtestd runs as, so it can do what that
  user can. Computers with control may already send a node new code, which is the same power.
- Runs a node starts itself are off on a shared node unless `[node] daemon_runs = true`, and
  then take only git sources, never this host, a directory or secrets.

## Guests

- VMs trust one SSH key per node (`identity/guest_ed25519`). The node gives it to paired
  computers, whose CLIs use it through the relay. A guest's SSH listens on the node's
  `127.0.0.1` only, and only a lease's holder may open a relay to it, so the key opens
  nothing else.
- Physical machines use a separate key (`physical/id_ed25519`) that never leaves the
  computer and is never served by the daemon.
- Guests run project code and could be compromised by it. They reach the node only through
  QEMU's user-mode network. The network port requires a paired computer's certificate, which a
  guest doesn't have. The progress endpoint a guest can reach (`10.0.2.100`) only accepts
  progress for that guest.

## Blueprints

A blueprint never runs anything on the host. Its scripts run inside the VM being built, or
inside `docker build`. The host's part (downloading, checking hashes, converting disks,
generating cloud-init and Dockerfiles) is wjtest's own code, driven by the blueprint's
validated values: `https` URLs (or `http` with a pinned `sha256`), patterns matched with size
and time limits, and container Dockerfiles that can't mount host paths, use the host's
network or take secrets. Imports show every script before saving. See
[Blueprints](blueprints.md#trust).

## AI agents

An AI agent using wjtest runs as the user, so wjtest's rules for agents prevent mistakes but are not
a barrier: an agent that means to get around them can act outside wjtest. What wjtest does:

- It refuses an agent anything that stops or changes what it didn't make, uses this computer's
  own screen, or changes sharing, users and services, unless the user allows it
  ([AI agents](agents.md#what-an-agent-may-do)).
- Answering an agent's request is the user's alone: the API that answers refuses agents, and only
  takes requests from this computer's own user.
- Every picture an agent takes and every input it sends is recorded for review.

For a real barrier, run the agent as another user.

## Code and data on a node

A project's code is on a node only inside its leased instances (deleted on release), in
layers and build caches saved under its key, and nowhere else. Results never stay on a node.

What wjtest leaves to the node's owner:

- **Disk encryption**, so a stolen or retired machine doesn't leak code: LUKS unlocked by
  the TPM on Linux, FileVault on macOS (but a Mac node that logs in automatically needs
  FileVault off).
- **A host firewall** that denies inbound by default, with wjtest's port open.
- **Admin SSH** locked down: keys only, from admin machines or a VPN.
- `wjtest doctor` lists every socket listening on the network that isn't loopback or
  wjtest's own, and warns about each. On a Mac with the host screen shared, it checks the
  `pf` rule that keeps Screen Sharing reachable only through wjtestd.

`node install` runs the daemon as an unprivileged `wjtest` user (in the `kvm` and `docker`
groups on Linux), never as root, with its data readable by that user only.
