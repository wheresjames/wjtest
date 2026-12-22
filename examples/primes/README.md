# primes

A program that runs on several instances at once. The nodes share the work of counting prime
numbers, any of them can be asked for the result, and the result stays right while nodes are cut
off, killed or separated. It uses only Python's standard library.

| File | |
|---|---|
| `node.py` | The program. Every node runs it. |
| `ask.py` | Asks a node for the result and checks it: the test's assertion. |
| `wjtest.toml` | The group of three nodes, and its test. |

## The test

```sh
cd examples/primes
wjtest group test
```

starts three nodes, runs the steps in `wjtest.toml`, shows what every node writes as it happens,
and removes the group.

## By hand

```sh
wjtest group up                                  # three nodes, returns when they listen
wjtest group exec cluster/1 -- python3 ask.py    # 2262 primes below 20000, counted by node1, node2, node3
wjtest group netdown cluster/2
wjtest group exec cluster/1 -- python3 ask.py    # ... counted by node1, node3
wjtest group logs cluster
wjtest group ps
wjtest group down cluster
```

`wjtest group up --count 6` starts six.

## Over several computers

With another computer paired as `lab1`, with control of it, the same nodes spread over both:

```sh
wjtest group test --count 6 --per-computer 3 --across local,lab1
```

Its test asks for exactly three nodes, so for six use steps of their own, for example
`--steps 'exec 1 python3 ask.py --by 6'`.
