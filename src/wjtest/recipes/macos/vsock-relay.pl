#!/usr/bin/perl
# wjtest-vsock: the host's way into a macOS guest. Local Network privacy keeps
# the host's VM helper off the guest's NAT address, so wjtest comes in over the VM's virtio
# socket: a connection on vsock port 7300 names a TCP port on its first line ("22\n"), and the
# rest is relayed to 127.0.0.1:<port>. Typed in by Setup Assistant's recipe: short on purpose.
use Socket;use IO::Socket::INET;use IO::Select;$SIG{CHLD}='IGNORE';
socket(L,40,SOCK_STREAM,0)||die"vsock: $!";bind(L,pack('CCSLL',12,40,0,7300,0xFFFFFFFF))||die"bind: $!";listen(L,64);
while(1){accept(C,L)||next;if(fork){close C;next}
my$p='';while(sysread(C,my$b,1)){last if$b eq"\n";$p.=$b}
my$t=IO::Socket::INET->new(PeerAddr=>'127.0.0.1',PeerPort=>$p+0)||exit;
my$s=IO::Select->new(\*C,$t);while(my@r=$s->can_read){for(@r){sysread($_,my$b,65536)||exit;syswrite(fileno($_)==fileno(C)?$t:\*C,$b)}}exit}
