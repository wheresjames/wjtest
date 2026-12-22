# Groups

A group is several instances of one application, each in a container of its own, on a private
network where they find each other by name. It is started, broken, tested and removed as one
thing. Groups are for testing distributed applications: clusters, peers, replication, leader
election, failover.

[examples/primes](../examples/primes/) is a complete small project with a group and its test:

```sh
cd examples/primes
wjtest group test
```

Groups of different kinds, such as an application and its database, can share a
[network](networks.md).

In this page a **node** is a member of a group. Another computer is always called a computer.

## A group in wjtest.toml

```toml
[groups.cluster]
on = "debian-13-xfce"                  # a container target, <env>@<target> or image:<ref>
count = 3
packages = ["python3-venv"]            # cached, as in wjtest run
install = "python3 -m venv /opt/app && /opt/app/bin/pip install ."    # once, for all nodes
command = "exec /opt/app/bin/myapp --name $NODE_NAME --join $WJTEST_PEERS"   # on every node
env = { NODE_NAME = "Node{n}" }
port = 7000                            # what the application listens on
```

```sh
wjtest group up cluster                # returns when every node is ready
wjtest group ps
wjtest group logs cluster -f           # every node's output, merged
wjtest group exec cluster/2            # a shell in node2; -- <command> for a command
wjtest group down cluster
```

`up` on a group that is up replaces it, so changing the source and trying again is one command.
With one group in `wjtest.toml`, its name may be left out of `up` and `test`.

| Key | Default | |
|---|---|---|
| `on` | required | What the nodes run on |
| `command` | required, but for `image:<ref>` | What every node runs, by its shell, in the project's folder. See [An image as it is](#an-image-as-it-is) for a group without one. |
| `count` | 1 | How many nodes |
| `packages` | | System packages: a list, or a table per package manager |
| `install` | | A command run once, as root, in the project's folder; every node starts from the result |
| `env` | | Variables for every node |
| `port` | | The port the application listens on (TCP or UDP) |
| `ready` | | A command that succeeds in a node once it is ready |
| `ready_timeout` | `"60s"` | How long a node may take to be ready |
| `start` | `"together"` | `"in-order"`: each node started when the one before it is ready |
| `root` | `false` | The command as root, not as a normal user |
| `memory` | | The most memory a node may use: `"512M"`, `"2G"` |
| `source` | `true` | `false`: without the project's files, for a finished image |
| `across`, `per_computer` | | See [Several computers](#several-computers) |

Without a `wjtest.toml`, or to change one of these for a single command, they are options:

```sh
wjtest group up --on image:python:3.13-alpine --count 3 --port 7000 \
    --env 'NODE_NAME=Node{n}' -- 'exec python3 node.py'
wjtest group up cluster --count 5
```

The group's name is then the folder's name, or `--name`. Two groups can be up at the same time
under different names; their networks are separate.

**The command is the container's main process.** When it ends, the node has ended. A command that
starts the application last should use `exec`, so that the application itself gets the signal of
`stop`.

### An image as it is

With `on = "image:<ref>"` and no `command`, a node runs the image's own command, as the image's own
user and in its own folder: a database, a queue, a proxy.

```toml
[groups.db]
on = "image:postgres:17"
env = { POSTGRES_PASSWORD = "test" }
port = 5432
```

The project's files aren't copied into it, and `packages` and `install` can't be used. The image has to
contain a shell (`sh`), which holds the command back until the network is ready. `root = true` runs
it as root in place of the image's user.

## What each node knows

`{n}` (from 1) and `{i}` (from 0) are replaced by the node's number in `env`, `command` and `ready`,
and in the commands of `exec` and `until` steps. `${NAME}` and `$NAME` are left to the node's
shell. `install` runs once for all nodes, so it has no number.

| Variable | Node 2 of 3 |
|---|---|
| `WJTEST_GROUP` | `cluster` |
| `WJTEST_NODE`, `WJTEST_NODES` | `2`, `3` |
| `WJTEST_NODE_NAME` | `node2`: its host name, and its name on the network |
| `WJTEST_NODE_IP` | Its address on the group's network. It stays the same when the node is stopped and started. |
| `WJTEST_PEERS` | `node1:7000,node3:7000` (names alone without `port`) |
| `WJTEST_NETWORK` | `cluster`: the name of the network it is on |

On the network of its own that a group has, a node can also be reached as `cluster2` (`cluster` in a
group of one) and `cluster2.cluster.test`. On a [shared network](networks.md#names) these names take
the place of `node2` in the variables.

One node that differs, such as a first node that starts the cluster, tests `$WJTEST_NODE` in its
command.

## When a node is ready

With `ready`, when that command succeeds in the node. Else with `port`, when something listens on
it. Else when the command has run for 3 seconds. A node that ends, or takes longer than
`ready_timeout`, fails `up`: the end of its output is shown and the group is removed.

An application that listens on 127.0.0.1 works alone and can't be reached by the other nodes. When
only the loopback address has `port` open, `up` says so.

No node's command starts before every node of the group has its place on the network (with
`start = "in-order"`, too), so a name never fails to resolve because a node is late.

## In the web UI and the widget

A group is one entry on each computer it has nodes on, and counts as one in the numbers on the tabs.
On Running and Machines › Dashboard its line unfolds to a link for each node: its log and a shell.
Machines › Docker has a card for it, and [Machines › Networks](web-ui.md#networks) shows its nodes with
their faults. Nodes are started, stopped and removed with `wjtest group`; the card and each node have a
button that copies the command. The [desktop widget](web-ui.md#the-widget) shows the group and how many
nodes run.

## Faults

Nodes can be stopped, frozen, cut off, separated or given a bad connection while the group runs.
Each fault is a command, and the same words are the steps of a test:

| Step | Command | What it does | What it imitates |
|---|---|---|---|
| `stop 2` | `group stop cluster/2` | SIGTERM, then SIGKILL after 10 s | A clean shutdown, an upgrade |
| `kill 2` | `group kill cluster/2` | SIGKILL | A crash, a power cut |
| `start 2` | `group start cluster/2` | Starts it again with its files, and waits until it is ready | A restart |
| `pause 2`, `resume 2` | `group pause cluster/2` | Freezes every process | A stalled computer |
| `netdown 2`, `netup 2` | `group netdown cluster/2` | Drops everything it sends and gets | A pulled cable |
| `split 1 2,3`, `heal` | `group split cluster 1 2,3` | The sides can't reach each other; within a side all works | A partition |
| `net 2 delay=200ms loss=5%` | `group net cluster/2 ...` | A bad connection for what it sends; `net 2 ok` ends it | A slow or failing link |

`net` takes `delay`, `jitter` (varies the delay), `loss`, `corrupt`, `duplicate` and `rate`
(`rate=1mbit`). A new `net` replaces the node's earlier one, and a new `split` the earlier split.

Nodes are `2`, `2,3`, `1-3` or `all`.

- **Packets are dropped, not refused.** The application isn't told: its connections hang until a
  timeout, as they do in a real outage.
- **`exec` works in a node that is cut off**, so a test can ask it what it believes.
- **A fault lasts until it is ended**, also across `kill` and `start`: a node that restarts during a
  partition is on its side of it before its command runs.

`wjtest group do cluster 'netdown 2; sleep 3s; netup 2'` runs several in turn.

## A group's test

```toml
[groups.cluster.test]
timeout = "5m"
steps = """
exec 1 myapp put key value
split 1 2,3                            # the leader is alone
until 10s exec 2 myapp is-leader-elected
heal
until 10s exec 1 myapp get key         # the old leader rejoins
"""
```

`wjtest group test cluster` starts a fresh group, runs its test, collects every node's output and
removes the group.

Besides the faults, there are these steps:

| Step | |
|---|---|
| `sleep 3s` | Waits (`200ms`, `2m`; a bare number is seconds) |
| `ready 2` | Waits until the node is ready; fails after `ready_timeout` |
| `exec 2 <command>` | Runs it in the node; an exit status other than 0 fails the test |
| `until 10s exec 2 <command>` | Repeats it until it succeeds; fails after 10 s |

Steps are separated by `;` or new lines, outside quotes. `#` starts a comment.

A test has one or more of these keys:

| Key | |
|---|---|
| `steps` | The steps above |
| `command` | A command in one more container on the group's network, as a client of the group. With `steps`, both start together. |
| `host` | A script on this computer, for what steps can't say. It gets `WJTEST_GROUP`, and `WJTEST`, a command line that runs wjtest: `$WJTEST group kill "$WJTEST_GROUP/1"`. It is used alone. |
| `timeout` | How long the test may take, once the group is up (`"10m"`) |
| `reports` | The test reports `command` writes, by pattern; JUnit, CTest and TAP files are found without it |
| `allow_exit` | `true`: a node may end by itself |

The test passes when every step held, the command or script succeeded, no test report has a
failure, and **no node ended by itself**. The last one is there so that a crash isn't hidden by a
failover that works. Nodes that the test stopped or killed don't count.

| Option | |
|---|---|
| `--steps '<steps>'` | These steps, in place of the test in `wjtest.toml` |
| `--keep-failed` | Leave the group up when the test fails |
| `--repeat N` | The whole test N times, each on a fresh group, to find failures that come and go |

What a test leaves, in `.wjtest/runs/<run>/<group>/`:

| File | |
|---|---|
| `nodes.log` | Every node's output and the steps, merged in order of time |
| `nodes/node1.log` | One node's |
| `results.json` | Each step, the command and the nodes as checks, for the [report](reports.md) |
| `reports/` | The command's test reports |

```
    7.4s  -- kill 3
    7.6s  -- exec 2 python3 ask.py --by 2
    9.0s  node2   no answer from node3:7000: its work goes to the others
    9.0s  node2   > 2262 primes below 20000, counted by node1, node2
```

Lines that start with `--` are the steps. A `>` marks what an `exec` wrote, as opposed to the
node's own output.

To have `wjtest test --all` run groups after the project's other targets, list them:

```toml
[targets]
groups = ["cluster"]
```

`wjtest test group:cluster` runs one.

## Several computers

A group can be spread over this computer and others it has [control](sharing.md) of:

```toml
[groups.cluster]
count = 9
per_computer = 3                       # at most 3 on each
across = ["local", "lab1", "lab2"]     # local: this computer
```

`--across local,lab1,lab2 --per-computer 3` does the same for one command. Nodes are placed in
blocks: 1 to 3 on the first computer, 4 to 6 on the second. Without `per_computer` they are spread
evenly. When they don't fit, `up` refuses before it starts anything.

Everything works as it does on one computer: names, addresses, `logs`, `exec`, and faults, also
between nodes on different computers.

```
  this computer                                              lab1
  ┌ group's network 10.x.1.0/24 ───────┐    ┌ group's network 10.x.2.0/24 ───────┐
  │ node1  node2  node3 ──► gateway    │    │    gateway ◄── node4  node5  node6 │
  └───────────────────────────│────────┘    └───────│────────────────────────────┘
                           wjtestd ═══ TLS, 7311 ═══ wjtestd
```

- **The network** goes through the connection the two wjtestd already have. No other port, VPN or
  firewall change is needed. This computer is the hub: lab1 and lab2 don't have to reach each other.
- **The project** is installed once, here, and the result is copied: the first time whole, then only
  what changed.
- **The logs** are in order by this computer's clock; the difference to each of the others is
  measured at `up`.
- **A connection that is lost** during a test ends it as an error, not as a failure of the
  application, which saw a partition the test didn't make. Outside a test it is made again by
  itself; meanwhile the nodes on each side keep running.

Each computer needs Docker or Podman, the same version of wjtest, and the same kind of processor
as this one.

There are limits:

- No multicast or broadcast between computers. An application that finds its peers that way finds
  only those on the same computer.
- All traffic between computers passes through this one, in one connection each. That suits tests of
  behaviour, not of throughput.
- Nodes on one computer are closer to each other than to the rest. `net` can even that out.

## Clean-up

`wjtest group down <group>` removes a group's containers, network and image on every computer, and
`wjtest group down --all` every group. A test, an `up` that fails and Ctrl+C remove their group
themselves.

A group that is forgotten ends after 8 hours; wjtestd removes it. An
[AI agent's](agents.md#what-an-agent-may-do) ends with the agent's time for containers. A computer that has been
without the computer a group was started from for 10 minutes removes its part.

## What groups don't do

- They run in containers, not in VMs. A Linux VM can [join a group's network](networks.md#vms), to look at
  it from inside or to use the application from a desktop.
- All nodes of a group run the same image and command. Different ones are several groups on one
  [network](networks.md).
- They need this computer's Docker or Podman: a project with [`[targets] local =
  false`](projects.md#targets) is refused.
- They are for testing an application, not for running it: there are no volumes, restarts or load
  balancing. A project with a Compose file can run it in a VM (`--packages docker`).
