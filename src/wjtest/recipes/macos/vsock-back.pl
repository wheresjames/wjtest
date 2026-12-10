#!/usr/bin/perl
# wjtest-vsock-back: a macOS guest's way back to wjtest, as QEMU's guests
# have http://10.0.2.100/. Listens on 127.0.0.1:7301 in the guest; each connection is relayed
# to the host's vsock port 7301, where wjtest-vz runs `wjtest guest-progress <ref>` for it:
# progress (agent/progress.py) and the network watch (agent/net.py, the checks' C11).
# Started by wjtest over SSH before the checks (providers/vz.py); a second copy finds the port
# taken and leaves.
use strict;
use warnings;
use Socket;
use IO::Socket::INET;
use IO::Select;
$SIG{CHLD} = 'IGNORE';
my $port = shift || 7301;
my $l = IO::Socket::INET->new(LocalAddr => '127.0.0.1', LocalPort => $port, Listen => 16, ReuseAddr => 1)
  or exit 0;                                     # already running
while (1) {
    my $c = $l->accept or next;
    if (fork) { close $c; next; }
    # AF_VSOCK (40) to the host (CID 2): struct sockaddr_vm { len, family, reserved, port, cid }
    socket(my $v, 40, SOCK_STREAM, 0) or exit 1;
    connect($v, pack('CCSLL', 12, 40, 0, $port, 2)) or exit 1;
    my $s = IO::Select->new($c, $v);
    while (my @r = $s->can_read) {
        for my $h (@r) {
            my $n = sysread($h, my $b, 65536);
            if (!$n) {
                # One side is done: let the other finish what it has to say (HTTP/1.0).
                shutdown(($h == $c ? $v : $c), 1);
                $s->remove($h);
                exit 0 unless $s->count;
                next;
            }
            syswrite($h == $c ? $v : $c, $b);
        }
    }
    exit 0;
}
