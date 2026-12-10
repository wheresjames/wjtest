"""A container's packets as pcap on stdout, for wjtest to watch its network (netwatch.py), as
QEMU's filter does a VM's: run as root in a container that shares the watched one's network
(`--network container:<name> --cap-add NET_RAW`), by wjtest, never by a project's checks.

    python3 netcap.py [snap]        # each frame's first `snap` bytes (default 1514), lo left out

Linux only; standard library only.
"""

import socket
import struct
import sys
import time

ETH_P_ALL = 0x0003


def main(argv):
    snap = int(argv[0]) if argv else 1514
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    out = sys.stdout.buffer
    # pcap's global header: microseconds, version 2.4, Ethernet frames.
    out.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, snap, 1))
    out.flush()
    while True:
        frame, addr = s.recvfrom(65535)
        if addr[0] == "lo":
            continue
        t = time.time()
        part = frame[:snap]
        out.write(struct.pack("<IIII", int(t), int((t % 1) * 1e6), len(part), len(frame)) + part)
        out.flush()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (BrokenPipeError, KeyboardInterrupt):
        pass
