"""Asks a node how many primes there are below 20000 and checks the answer.

    python3 ask.py [node] [--by N]     --by: this many nodes must have taken part

It exits with 0 when the answer is right, which is what makes it a test."""

import argparse
import json
import sys
import urllib.request

BELOW, EXPECTED = 20000, 2262

p = argparse.ArgumentParser()
p.add_argument("node", nargs="?", default="localhost")
p.add_argument("--by", type=int, help="how many nodes must have taken part")
a = p.parse_args()

with urllib.request.urlopen(f"http://{a.node}:7000/count?to={BELOW}", timeout=10) as r:
    answer = json.load(r)
by = sorted(answer["nodes"])
print(f"{answer['primes']} primes below {BELOW}, counted by {', '.join(by)}")
if answer["primes"] != EXPECTED:
    sys.exit(f"wrong: there are {EXPECTED}")
if a.by and len(by) != a.by:
    sys.exit(f"{len(by)} nodes took part, not {a.by}")
