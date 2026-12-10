"""Which process makes each connection in a container, for wjtest's watch of its network
(netwatch.ProcLog), as bpftrace's connections.bt does in a Linux guest: run by wjtest in the
container, as the session's user (every process of the session is that user's), never by a
project's checks.

    python3 netprocs.py [seconds between samples, default 0.1]

It samples the processes' sockets (/proc), and writes a line for each new connection:
N <proto> <pid> <comm> <4|6> <address> <port> <ppid> <parent comm> <ancestors...> (tab
separated). A connection that opens and closes between two samples isn't seen; name lookups
aren't seen as lookups (their packets are, on the wire). Standard library only.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import proc  # noqa: E402


def _comm(pid):
    return proc.name(pid) or "?"


def _lineage(pid, depth=6):
    """[(ppid, its comm), then the comms above it]."""
    out = []
    p = proc.parent(pid)
    first = p
    while p > 1 and len(out) < depth:
        out.append(_comm(p))
        p = proc.parent(p)
    return first, out


def _mine():
    uid = os.getuid()
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if os.stat(f"/proc/{d}").st_uid == uid:
                    yield int(d)
            except OSError:
                pass


def main(argv):
    every = float(argv[0]) if argv else 0.1
    me = os.getpid()
    seen = set()
    print("Attaching (netprocs: sampling sockets)", flush=True)
    while True:
        table = proc.proc_net()                       # the network namespace's sockets
        owners = {}
        for pid in _mine():
            if pid == me:
                continue
            for inode in proc._socket_inodes(pid):
                if inode in table:
                    owners.setdefault(inode, pid)
        for inode, pid in owners.items():
            sproto, _local, remote, listening = table[inode]
            if listening or not remote[1]:
                continue
            key = (pid, sproto, remote)
            if key in seen:
                continue
            seen.add(key)
            ppid, above = _lineage(pid)
            parent = above[0] if above else "?"
            fam = "6" if ":" in remote[0] else "4"
            print("\t".join(["N", sproto, str(pid), _comm(pid), fam, remote[0], str(remote[1]), str(ppid), parent,
                             *above[1:6]]), flush=True)
        if len(seen) > 20000:
            seen.clear()
        time.sleep(every)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (BrokenPipeError, KeyboardInterrupt):
        pass
