# Networks

A network is a private network with a name. [Groups](groups.md), terminals, runs and Linux VMs that are
put on it reach each other by name, whatever each one is. It is started, broken, tested and removed as
one thing. Networks are for testing applications made of different parts: a database beside a server, a
desktop client against a cluster.

[examples/shop](../examples/shop/) is a complete small project with a network and its test: two
instances of an application that lose their database and recover.

```sh
cd examples/shop
wjtest network test
```

A group that is started without a network has one of its own, which ends with it. A network is needed
only where different groups, or other containers, have to meet. A terminal or a VM can also join a
group's own network, by the group's name, to look at it from inside: `--network cluster`.

## By hand

```sh
wjtest network up shop
wjtest group up db  --network shop --on image:postgres:17 --port 5432 --env POSTGRES_PASSWORD=test
wjtest group up app --network shop --on image:python:3.13 --count 3 --port 8000 -- 'exec python3 app.py --db db:5432'
wjtest term --on debian:13 --network shop --as client      # a shell on the network
wjtest run --on debian:13 --network shop -- ./load-test.sh app1:8000
wjtest lease debian-13-xfce --network shop --as desktop    # a VM on it

wjtest network ps shop
wjtest network down shop
```

```
shop  10.231.0.0/20 · 7.9 h left
  db      running       10.231.1.10     group db
  app1    running       10.231.1.11     group app           netdown
  app2    running       10.231.1.12     group app
  app3    running       10.231.1.13     group app
  client  running       10.231.1.14     terminal
  desktop running       10.231.1.15     vm
```

On the command line only `network up` makes a network. A mistyped name after `--network` is an error, not
a new, empty network.

## Names

| Member | Name |
|---|---|
| A group of one node | The group's name: `db` |
| A group of several | `app1`, `app2`, ... |
| A terminal, a run or a VM | `--as client`; else the name of the image, target or machine, with a number when it is taken |

- Every member can resolve every other, also one that joined later. The full name has the network's
  domain: `db.shop.test`.
- Inside its own group a node is also `node1`, `node2`, ..., as in a group without a shared network.
- Two members can't have the same name: the second is refused.
- Other names go to the container engine's own server, so the internet works as in any container.

On a shared network, `WJTEST_NODE_NAME` and `WJTEST_PEERS` have these names (`app1:8000,app3:8000`),
which mean the same to every member. `WJTEST_NETWORK` is the network's name.

## A network in wjtest.toml

```toml
[groups.db]                            # no command: the image runs its own
on = "image:postgres:17"
env = { POSTGRES_PASSWORD = "test" }
port = 5432

[groups.app]
on = "debian-13-xfce"
count = 3
command = "exec python3 app.py --db db:5432"
port = 8000

[networks.shop]
members = ["db", "app"]                # started in this order

[networks.shop.test]
steps = """
kill db
until 10s exec app1 python3 app.py status --db down
start db
until 10s exec app1 python3 app.py status --db ok
"""
```

| Key | Default | |
|---|---|---|
| `members` | | Groups of `[groups]`, each started when the one before it is ready |
| `internal` | `false` | `true`: no way out. The members reach each other only, on this computer only. |
| `test` | | See [A network's test](#a-networks-test) |

`wjtest network up shop` makes the network and starts its members; one that is up from the same folder
is replaced. When a member can't be started, everything is removed. Without `[networks.shop]`, the
same command makes an empty network.

`[network]`, without a name, is a different section: what an application [may connect
to](projects.md#network).

## Faults

They are those of a [group](groups.md#faults), with members' names in place of numbers:

```sh
wjtest network kill shop/db
wjtest network netdown shop/app1,app2
wjtest network split shop db,app1 app2,app3
wjtest network heal shop
wjtest network net shop/client delay=200ms loss=5%
wjtest network do shop 'kill db; sleep 3s; start db'
```

A name is a member's (`db`, `app1`), several (`app1,app2`, `app1-3`), a group's for all of its nodes
(`app`), or `all`.

- `netdown`, `split`, `net` and `exec` work on every member. `stop`, `kill`, `start`, `pause` and
  `resume` work on the nodes of groups; a VM is stopped and started with `wjtest vm`.
- [Machines › Networks](web-ui.md#networks) in the web UI shows the members with their faults, and has
  buttons for `netdown`, `split` and their ends.
- There is one `split` at a time on a network. `wjtest group split` on one of its groups replaces it.
- A member on no side of a split reaches everyone. Names go on being answered on every side.
- `netdown` cuts off the name server too: names of the other groups' nodes then fail to resolve, after
  a timeout. Those of the node's own group go on resolving.

## A network's test

`wjtest network test shop` starts fresh groups, runs the steps, collects every node's output and
removes everything. It takes `--steps`, `--timeout`, `--keep-failed` and `--repeat N`, passes and
fails, and leaves the same files as [a group's test](groups.md#a-groups-test), with the members'
names.

| Key of `[networks.<name>.test]` | |
|---|---|
| `steps` | The steps, with members' names |
| `host` | A script on this computer, in place of steps. It gets `WJTEST_NETWORK`, and `WJTEST`, a command line that runs wjtest |
| `timeout` | How long the test may take, once every group is ready (`"10m"`) |
| `allow_exit` | `true`: a node may end by itself |

There is no `command`: a network has no image to run one in. `exec` runs a command in a node.

To have `wjtest test --all` run it after the project's other targets, list it:

```toml
[targets]
networks = ["shop"]
```

`wjtest test network:shop` runs one.

## What may join

- **Containers of this computer:** `wjtest group up`, `wjtest term` and `wjtest run`, each with
  `--network`.
- **Linux VMs** of this computer, and VMs leased on other computers: see [VMs](#vms).
- **Groups on several computers.** With `--across`, or `across` in `wjtest.toml`, the network extends
  to those computers, with the [limits a group has there](groups.md#several-computers).
- **A terminal** goes when its last shell ends, so `--network` can't be combined with `--keep`.
- **A target whose [network is off](containers.md)** only joins a network made with `--internal`, so
  that joining gives it no access to the internet.
- **An AI agent** uses only networks it made. See [AI agents](agents.md#what-an-agent-may-do).

Every member can reach every open port of every other. Networks are separate from each other.

## VMs

```sh
wjtest lease debian-13-xfce --network shop --as desktop
wjtest vm up debian-13-xfce/look --on setup --keep --network shop
wjtest term --on debian-13-xfce --network shop
wjtest run  --on debian-13-xfce --network shop -- ./test.sh
```

In the web UI, **Join a network** in the dialog that starts a VM lists the networks and groups that are
up. **New network…** there makes one with the VM, for groups that are started later:

```sh
wjtest group up app --network shop      # one group
wjtest network up shop                  # the groups of [networks.shop]
```

`network up` leaves such a network and its VM as they are, and starts or replaces the groups on it.
`network test` needs a network of its own and is refused while one of that name is up.

The VM's page shows its name on the network.

- **A VM joins when it starts.** A running one has to be stopped first.
- **Its other connection stays.** It has a second network card for the network. SSH, wjtest and the
  internet use the first, also while the VM is cut off from the network.
- **The address is given by DHCP** and set over SSH where the system leaves the card alone. Stopped and
  started again, a VM has the same name and address. An address that a member gives back is the last to
  be given to another.
- **Names are written into `/etc/hosts`**, and changed there when a member joins or leaves. They go on
  resolving while the VM is cut off. A machine without wjtest's tools gets an address but no names.
- **`WJTEST_NETWORK`, `WJTEST_NODE_NAME` and `WJTEST_NODE_IP`** are in `/etc/environment`, for
  commands and new sessions. An application that announces its own address needs `WJTEST_NODE_IP`: the
  address of the first card is the same in every VM.
- **A kept VM** joins the network of that name at each start while one is up, and starts without it
  otherwise.
- **Requirements:** a Linux computer with QEMU 8.0 or later, and a container engine that runs on the
  computer itself. Docker Desktop runs in a virtual machine of its own and can't take a VM.
- Windows and macOS VMs can't join.

### VMs on other computers

```sh
wjtest lease lab1/debian-13-xfce --network shop --as desktop
wjtest term --on lab1/debian-13-xfce --network shop
wjtest run  --on lab1/debian-13-xfce --network shop -- ./test.sh
```

The network extends to that computer, and the VM is a member like any other: names, faults, steps and
`exec` work on it from here. `network ps` shows the computer it is on.

- **It is on the network until its lease ends.** A lease that waits for its turn has its name and address
  already, and is shown as `starting`.
- **This computer needs control of the other one,** and both need the same version of wjtest. The
  [requirements](#vms) above are the other computer's.
- **A kept VM** (`vm up --keep`) joins networks of its own computer only.
- The [limits between computers](groups.md#several-computers) apply.

## How it works

On each computer a network is a bridge of the container engine and one container, the **switch**. The
switch answers names and passes the packets for members on other computers, through the connection
the two wjtestd have. Its image is built the first time a group or a network is started, which needs
the internet once. A VM's second card is connected to the switch through a socket in wjtest's folder,
so nothing on the computer's own network changes and nothing needs root.

Addresses are given by wjtest, from a range that is unused on this computer when the network is made.
A group on another computer is refused when the range is in use there.

## Clean-up

`wjtest network down shop` removes its groups and the network on every computer. Terminals, runs and
VMs on it are disconnected and go on without it. Machines › Networks has it as **Remove**.

A network that is forgotten ends after 8 hours, with its groups; an agent's ends with the agent's
time for containers. A group never outlasts the network it is on.
