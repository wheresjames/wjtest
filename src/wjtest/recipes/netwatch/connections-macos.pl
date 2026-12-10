# Which process makes each connection and lookup in a macOS guest (wjtest's netwatch.py, the
# VM page's Network tab), from tcpdump on Apple's pktap interface (-k: each packet with the
# process whose socket sent it, and the one it was sent for, "eproc"). wjtest runs, over SSH
# with a terminal (so both end with the connection):
#
#   sudo -n tcpdump -i pktap,all -k -n -l --immediate-mode -tt -s 256 | perl connections-macos.pl
#
# and reads the same lines as connections.bt's, each after the packet's time (@<Unix ms>):
#
#   @<ms> N <tcp|udp> <pid> <name> <4|6> <address> <port> <parent pid> <parent name> <ancestors…>
#   @<ms> D DnsQuery <pid> <name> <name looked up> <parent pid> <parent name> <ancestors…>
#   . <ms>                                  each second: alive, and the guest's clock
#
# N: what a process sends out (once per process, protocol, address and port every ten seconds).
# D: a DNS query; mDNSResponder sends them all, for the program that asked (its eproc), which
# the line names. Loopback (lo0) is left out: within the guest, not the network.
#
# mDNS (.local, port 5353) is different: pktap names mDNSResponder itself for those. Its log
# says who asked ("DNSServiceGetAddrInfo START … client pid: 495 (dns-sd)", the name itself
# masked by macOS's privacy rules), so an mDNS query is named after the lookup that started
# nearest it in time (log stream, read beside tcpdump; held a moment, as the log can lag).
use strict;
use warnings;
use IO::Select;
use Time::HiRes qw(time);
use Time::Local qw(timelocal);

$| = 1;
my %procs;                     # pid -> [name, parent pid]
sub refresh {
    %procs = ();
    open(my $ps, '-|', 'ps', '-axo', 'pid=,ppid=,ucomm=') or return;
    while (<$ps>) {
        $procs{$1} = [$3, $2] if /^\s*(\d+)\s+(\d+)\s+(.*?)\s*$/;
    }
    close $ps;
}
# parent pid, parent name, then the names above it (five at most; each process once).
sub lineage {
    my ($pid) = @_;
    refresh() unless $procs{$pid};
    my $ppid = $procs{$pid} ? $procs{$pid}[1] : 0;
    my $pname = $ppid && $procs{$ppid} ? $procs{$ppid}[0] : '?';
    my (@up, %seen);
    $seen{$pid} = $seen{$ppid} = 1;
    my $cur = $ppid && $procs{$ppid} ? $procs{$ppid}[1] : 0;
    while (@up < 5 && $cur && $procs{$cur} && !$seen{$cur}) {
        $seen{$cur} = 1;
        push @up, $procs{$cur}[0];
        $cur = $procs{$cur}[1];
    }
    @up = ('?') unless @up;
    return ($ppid, $pname, @up);
}

my %said;                      # what was told in these ten seconds
my $window = int(time() / 10);
sub once {
    my ($key) = @_;
    my $w = int(time() / 10);
    if ($w != $window) { %said = (); $window = $w; }
    return 0 if $said{$key}++;
    return 1;
}

sub clean { my ($s) = @_; $s =~ s/[\t\r\n]/ /g; return $s; }

# A process's name the same in each line: the packet's, made whole from ps where pktap cut it
# (it cuts the process a packet was sent for, eproc, at 15 characters; ps gives 16).
sub name_of {
    my ($pid, $given) = @_;
    my $known = $procs{$pid} ? $procs{$pid}[0] : '';
    return length($known) > length($given) && substr($known, 0, length $given) eq $given ? $known : $given;
}
# What ps said may be from before the process became what it is (a shell's child, before it
# ran the program): another name than the packet's is looked up again.
sub current {
    my ($pid, $given) = @_;
    my $known = $procs{$pid} ? $procs{$pid}[0] : undef;
    refresh() if !defined $known || substr($known, 0, length $given) ne $given;
}

# mDNSResponder's lookups as its log has them: [epoch seconds, pid, name], the last minute's.
my @asks;
sub log_line {
    my ($l) = @_;
    return unless $l =~ /^(\d+)-(\d+)-(\d+) (\d+):(\d+):(\d+)(\.\d+)?\s.*?DNSService(?:GetAddrInfo|QueryRecord) START\b/;
    my ($t) = timelocal($6, $5, $4, $3, $2 - 1, $1) + ($7 || 0);
    my ($pid, $name) = $l =~ /client pid: (\d+) \(([^)]*)\)/;
    ($pid, $name) = $l =~ /PID\[(\d+)\]\(([^)]*)\)/ unless defined $pid;
    return unless defined $pid;
    push @asks, [$t, $pid, $name];
    shift @asks while @asks && $asks[0][0] < time() - 60;
}

# mDNS queries waiting for the log to catch up: [packet time, ms, names...]; and who each name
# was first asked for: name -> [pid, name, time].
my @pending;
my %named;
sub asker {
    my ($t) = @_;
    my ($best, $gap);
    for my $a (@asks) {
        my $d = $t - $a->[0];
        next if $d < -0.5 || $d > 5;                 # started just before it (or a hair after)
        ($best, $gap) = ($a, abs $d) if !defined $gap || abs($d) < $gap;
    }
    return $best;
}
sub flush_mdns {
    my ($all) = @_;
    while (@pending && ($all || $pending[0][0] < time() - 1.5)) {
        my ($t, $ms, @names) = @{ shift @pending };
        my $a = asker($t);
        for my $name (@names) {
            # A name keeps the asker it was first matched with (mDNSResponder asks again for it
            # in later packets, beside other programs' new questions); a new one, the nearest.
            delete $named{$name} if $named{$name} && $named{$name}[2] < $t - 60;
            $named{$name} ||= $a ? [$a->[1], $a->[2], $t] : [0, 'mDNSResponder', $t];
            my ($wpid, $who) = @{ $named{$name} };
            next unless once("D $wpid $name");
            current($wpid, $who) if $wpid;
            my @up = $wpid ? lineage($wpid) : ('?', '?', '?');
            print join("\t", "\@$ms", 'D', 'DnsQuery', $wpid, clean($wpid ? name_of($wpid, $who) : $who), clean($name), @up), "\n";
        }
    }
}

sub line {
    my ($l) = @_;
    # 1795798179.105789 (en0, proc mDNSResponder:179, eproc curl:717, svc BE, out, so) IP a.p > b.p: …
    return unless $l =~ /^(\d+)\.(\d+) \((.*?)\) (IP6?) (\S+) > (\S+?): (.*)$/;
    my ($sec, $frac, $meta, $ip, $dst, $rest) = ($1, $2, $3, $4, $6, $7);
    my @m = split /, /, $meta;
    return if $m[0] eq 'lo0' || !grep { $_ eq 'out' } @m;
    my ($pname, $pid) = $meta =~ /(?:^|, )proc (.*?):(\d+)(?:,|$)/;
    my ($ename, $epid) = $meta =~ /(?:^|, )eproc (.*?):(\d+)(?:,|$)/;
    return unless defined $pid;
    # The kernel's own (DHCP): pid 0, no name; macOS calls it kernel_task.
    $pname = $pid == 0 ? 'kernel_task' : "pid$pid" if $pname eq '';
    my ($addr, $port);
    if ($ip eq 'IP') { ($addr, $port) = $dst =~ /^(\d+\.\d+\.\d+\.\d+)\.(\d+)$/; }
    else { ($addr, $port) = $dst =~ /^([0-9a-fA-F:]+(?:%\S+)?)\.(\d+)$/; }
    return unless defined $port;                     # ICMP and the like: no port
    my $ms = $sec . substr($frac . '000', 0, 3);
    my $fam = $ip eq 'IP6' ? 6 : 4;
    if ($port == 5353 && $rest =~ /\?/) {
        # "0 [2q] PTR (QU)? _rdlink._tcp.local. A (QU)? wjprobe-host.local. (55)": the hosts
        # asked for (a service browse's _x._tcp names are the system's own, left out).
        my @names = grep { !/^_/ } $rest =~ /\? (\S+?)\.? /g;
        push @pending, ["$sec.$frac", $ms, @names] if @names;
        return;
    }
    if ($port == 53 && $rest =~ /^\d+\+?\s+(?:\[[^\]]*\]\s+)?\w+\? (\S+?)\.? \(/) {
        my $name = $1;
        # The program that asked (mDNSResponder asks for it), else whoever sent it.
        my ($who, $wpid) = (defined $epid && $ename ne '') ? ($ename, $epid) : ($pname, $pid);
        return unless once("D $wpid $name");
        current($wpid, $who);
        my @up = lineage($wpid);
        print join("\t", "\@$ms", 'D', 'DnsQuery', $wpid, clean(name_of($wpid, $who)), clean($name), @up), "\n";
        return;
    }
    my $proto = $rest =~ /^Flags \[/ ? 'tcp' : 'udp';
    return unless once("N $pid $proto $addr $port");
    current($pid, $pname);
    my @up = lineage($pid);
    print join("\t", "\@$ms", 'N', $proto, $pid, clean(name_of($pid, $pname)), $fam, $addr, $port, @up), "\n";
}

refresh();
print "Attaching: pktap\n";
my $sel = IO::Select->new(\*STDIN);
# mDNSResponder's log, for whose mDNS lookups (best effort: without it they're mDNSResponder's).
my $lg;
# (WJTEST_MDNS_LOG: a command giving those lines instead, for wjtest's tests.)
my @logcmd = $ENV{WJTEST_MDNS_LOG} ? ('sh', '-c', $ENV{WJTEST_MDNS_LOG})
  : ('sudo', '-n', 'log', 'stream', '--style', 'compact', '--predicate',
     'process == "mDNSResponder" AND eventMessage CONTAINS " START"');
if (open($lg, '-|', @logcmd)) {
    $sel->add($lg);
}
my $lbuf = '';
my ($buf, $last) = ('', 0);
while (1) {
    for my $h ($sel->can_read(1)) {
        if ($lg && $h == $lg) {
            my $n = sysread($lg, $lbuf, 65536, length $lbuf);
            if (!$n) { $sel->remove($lg); close $lg; $lg = undef; next; }
            while ($lbuf =~ s/^([^\n]*)\n//) { log_line($1); }
            $lbuf = substr($lbuf, -4096) if length $lbuf > 65536;
            next;
        }
        my $n = sysread(STDIN, $buf, 65536, length $buf);
        if (!$n) { flush_mdns(1); exit 0; }          # tcpdump ended (the connection went)
        while ($buf =~ s/^([^\n]*)\n//) { line($1); }
        $buf = substr($buf, -4096) if length $buf > 65536;
    }
    flush_mdns(0);
    if (time() - $last >= 1) {
        $last = time();
        print ". ", int($last * 1000), "\n";
    }
}
