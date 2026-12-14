// wjtest-vz: macOS guests through Apple's Virtualization.framework.
// One VM per process, as with QEMU; wjtest (providers/vz.py) builds this file with swiftc and
// signs it ad hoc with com.apple.security.virtualization the first time it needs it.
//
//   wjtest-vz latest                       the newest restore image this Mac runs: "<url> <version> <build>"
//   wjtest-vz create --ipsw F --dir D [--disk-gib 64] [--cpus 4] [--memory-mib 8192]
//                                          install macOS into D; prints "progress <0..1>" lines
//   wjtest-vz run --dir D --control SOCK [--vnc-socket SOCK] [--forward HOST:GUEST]...
//                 [--mac M] [--recovery] [--restore STATE] [--cpus N] [--memory-mib N] [--pid FILE]
//                 [--network off] [--capture FILE] [--suspendable] [--sound] [--guest-endpoint PORT=COMMAND]
//                 [--provision-user U --provision-password P [--provision-name N]]
//                                          run it until it stops; SOCK takes JSON lines:
//                                          {"cmd":"state"} {"cmd":"ip"} {"cmd":"stop"} {"cmd":"kill"}
//                                          {"cmd":"save","path":F} (pauses, saves, stops)
//                                          {"cmd":"savable"} (whether save would work, and why not)
//                                          {"cmd":"capture","id":I,"file":F,"snap":N}
//                                          {"cmd":"uncapture","id":I} {"cmd":"captures"}
//
// --network off: the VM's network card is a socket this process reads (VZ's file handle
// attachment), and nothing answers what the guest sends: no address, no route, no DNS. SSH
// still works (it goes over vsock). What the guest sends can be captured to pcap files
// (wjtest's netwatch.py, the Network tab): "capture" starts one (snap: bytes kept of each
// frame, 0 all), "uncapture" ends it; --capture FILE starts one at boot, id wjtest-netwatch.
//
// The guest is on Apple's NAT (192.168.64.0/24; its address from bootpd's leases by its MAC, for
// information). wjtest doesn't reach it there: macOS 15's Local Network privacy refuses that
// connection to a process in a desktop session that isn't an app a person has allowed. Instead
// --forward makes 127.0.0.1:HOST reach the guest's 127.0.0.1:GUEST over the VM's virtio socket,
// through wjtest-vsock in the guest (recipes/macos/vsock-relay.pl: vsock port 7300, the TCP
// port on the first line), so wjtest talks to it as to a QEMU guest. VNC: VZ's own server (a private class) listens on every
// interface, so it gets a random port and a random password that never leave this process;
// --vnc-socket is a Unix socket without authentication (as QEMU's vnc.sock) that logs in to it
// for each client, so wjtest's screenshots, screen view and Setup Assistant typing use it as
// they use QEMU's.
//
// macOS guests run only in a desktop (Aqua) session: from SSH, VZ fails ("Internal
// Virtualization error"); wjtestd runs in the node user's session.

import CommonCrypto
import Foundation
import Virtualization

setvbuf(stdout, nil, _IOLBF, 0)
signal(SIGPIPE, SIG_IGN)   // a VNC or SSH client that goes away must not take the VM with it

func die(_ msg: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write(("wjtest-vz: " + msg + "\n").data(using: .utf8)!)
    exit(code)
}

func say(_ msg: String) { print(msg) }

// An error with what's under it (Virtualization's own errors are often just "stopped
// unexpectedly"; the cause, when there is one, is an underlying error): one line.
func describe(_ error: Error) -> String {
    var parts: [String] = []
    var e: NSError? = error as NSError
    while let x = e, parts.count < 6 {
        parts.append("\(x.domain) \(x.code): \(x.localizedDescription)"
                     + (x.localizedFailureReason.map { " (\($0))" } ?? ""))
        e = x.userInfo[NSUnderlyingErrorKey] as? NSError
    }
    return parts.joined(separator: " <- ")
}

// Objects that must live as long as the process: the VM only holds its delegate weakly, and an
// optimized build may end a local's lifetime at its last use.
var keep: [AnyObject] = []

// ---- arguments -----------------------------------------------------------------------------------

var opts: [String: [String]] = [:]
var flags = Set<String>()
let argv = CommandLine.arguments
guard argv.count >= 2 else { die("wjtest-vz latest|create|run ...") }
let command = argv[1]
var i = 2
while i < argv.count {
    let a = argv[i]
    if a.hasPrefix("--") {
        let k = String(a.dropFirst(2))
        if ["recovery", "suspendable", "sound"].contains(k) {
            flags.insert(k)
        } else {
            guard i + 1 < argv.count else { die("\(a) needs a value") }
            opts[k, default: []].append(argv[i + 1])
            i += 1
        }
    }
    i += 1
}
func opt(_ k: String) -> String? { opts[k]?.last }
func need(_ k: String) -> String {
    guard let v = opt(k) else { die("--\(k) is needed") }
    return v
}

// ---- the machine's files -------------------------------------------------------------------------

struct Machine {
    let dir: URL
    var disk: URL { dir.appendingPathComponent("disk.raw") }
    var aux: URL { dir.appendingPathComponent("aux.img") }
    var hw: URL { dir.appendingPathComponent("hardware-model") }
    var id: URL { dir.appendingPathComponent("machine-id") }
}

func macConfig(_ m: Machine, platform: VZMacPlatformConfiguration, cpus: Int, memory: UInt64, mac: String?,
               attachment: VZNetworkDeviceAttachment = VZNATNetworkDeviceAttachment(),
               suspendable: Bool = false, sound: Bool = false) throws
    -> VZVirtualMachineConfiguration {
    let c = VZVirtualMachineConfiguration()
    c.platform = platform
    c.bootLoader = VZMacOSBootLoader()
    c.cpuCount = cpus
    c.memorySize = memory
    let gpu = VZMacGraphicsDeviceConfiguration()
    gpu.displays = [VZMacGraphicsDisplayConfiguration(widthInPixels: 1920, heightInPixels: 1200, pixelsPerInch: 80)]
    c.graphicsDevices = [gpu]
    c.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: try VZDiskImageStorageDeviceAttachment(url: m.disk, readOnly: false))]
    let net = VZVirtioNetworkDeviceConfiguration()
    net.attachment = attachment
    if let mac, let addr = VZMACAddress(string: mac) { net.macAddress = addr }
    c.networkDevices = [net]
    c.keyboards = [VZMacKeyboardConfiguration()]
    // A machine whose state is saved and restored (--suspendable, wjtest's leases) has no USB
    // devices: saving may stop the machine ("stopped unexpectedly") though
    // validateSaveRestoreSupport() doesn't object. The installer's typed recipes keep the USB
    // pointer.
    c.pointingDevices = suspendable ? [VZMacTrackpadConfiguration()]
        : [VZMacTrackpadConfiguration(), VZUSBScreenCoordinatePointingDeviceConfiguration()]
    // Nor an entropy device (as tart's --suspendable: "disables audio and entropy devices, and
    // switches to only Mac-specific input devices").
    c.entropyDevices = suspendable ? [] : [VZVirtioEntropyDeviceConfiguration()]
    // A sound card (--sound, a machine's sound = true): virtio sound with an output stream to
    // this Mac's default output, so what the guest plays can be played and captured in it (a
    // Core Audio tap). No input stream: that would need this Mac's microphone permission. tart
    // leaves audio out of saved states; if saving fails with it, wjtest marks the layer
    // unsavable and its leases boot instead.
    if sound {
        let out = VZVirtioSoundDeviceOutputStreamConfiguration()
        out.sink = VZHostAudioOutputStreamSink()
        let card = VZVirtioSoundDeviceConfiguration()
        card.streams = [out]
        c.audioDevices = [card]
    }
    c.memoryBalloonDevices = [VZVirtioTraditionalMemoryBalloonDeviceConfiguration()]
    c.socketDevices = [VZVirtioSocketDeviceConfiguration()]
    return c
}

func sparseDisk(_ url: URL, gib: UInt64) throws {
    FileManager.default.createFile(atPath: url.path, contents: nil)
    let h = try FileHandle(forWritingTo: url)
    try h.truncate(atOffset: gib * 1024 * 1024 * 1024)
    try h.close()
}

// ---- VNC: VZ's private server, through the Objective-C runtime (what tart uses) -----------------

func freePort() -> UInt16 {
    let s = socket(AF_INET, SOCK_STREAM, 0)
    defer { close(s) }
    var a = sockaddr_in()
    a.sin_family = sa_family_t(AF_INET)
    a.sin_addr.s_addr = inet_addr("127.0.0.1")
    var len = socklen_t(MemoryLayout<sockaddr_in>.size)
    _ = withUnsafePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(s, $0, len) } }
    _ = withUnsafeMutablePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(s, $0, &len) } }
    return UInt16(bigEndian: a.sin_port)
}

func randomPassword() -> String {
    let chars = Array("abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789")
    return String((0..<8).map { _ in chars[Int.random(in: 0..<chars.count)] })   // VNC uses 8
}

// The running VNC server (the "save" command stops it first: it reads the machine's screen).
var vncServer: AnyObject?

func startVNC(_ vm: VZVirtualMachine, port: UInt16, password: String) -> AnyObject? {
    guard let cls = NSClassFromString("_VZVNCServer") as? NSObject.Type,
          let secCls = NSClassFromString("_VZVNCAuthenticationSecurityConfiguration") as? NSObject.Type else {
        say("vnc: unavailable (no _VZVNCServer in this macOS)")
        return nil
    }
    let secInit = NSSelectorFromString("initWithPassword:")
    guard let secMethod = class_getInstanceMethod(secCls, secInit) else { say("vnc: no initWithPassword:"); return nil }
    typealias SecInit = @convention(c) (AnyObject, Selector, NSString) -> AnyObject
    let sec = unsafeBitCast(method_getImplementation(secMethod), to: SecInit.self)(
        secCls.perform(NSSelectorFromString("alloc")).takeUnretainedValue(), secInit, password as NSString)
    let sel = NSSelectorFromString("initWithPort:queue:securityConfiguration:")
    guard let method = class_getInstanceMethod(cls, sel) else { say("vnc: no initWithPort:queue:securityConfiguration:"); return nil }
    typealias Init = @convention(c) (AnyObject, Selector, UInt16, DispatchQueue, AnyObject) -> AnyObject
    let server = unsafeBitCast(method_getImplementation(method), to: Init.self)(
        cls.perform(NSSelectorFromString("alloc")).takeUnretainedValue(), sel, port, DispatchQueue.main, sec)
    (server as! NSObject).setValue(vm, forKey: "virtualMachine")
    _ = (server as! NSObject).perform(NSSelectorFromString("start"))
    return server
}

// VNC authentication: DES of the challenge, keyed by the password with each byte's bits reversed.
func vncResponse(_ password: String, _ challenge: [UInt8]) -> [UInt8] {
    var key = [UInt8](repeating: 0, count: 8)
    for (k, b) in Array(password.utf8.prefix(8)).enumerated() {
        var r: UInt8 = 0
        for bit in 0..<8 where b & (1 << bit) != 0 { r |= 1 << (7 - bit) }
        key[k] = r
    }
    var out = [UInt8](repeating: 0, count: 16)
    var moved = 0
    CCCrypt(CCOperation(kCCEncrypt), CCAlgorithm(kCCAlgorithmDES), CCOptions(kCCOptionECBMode), key, 8, nil,
            challenge, 16, &out, 16, &moved)
    return out
}

func readFull(_ fd: Int32, _ n: Int) -> [UInt8]? {
    var buf = [UInt8](repeating: 0, count: n)
    var got = 0
    while got < n {
        let r = buf.withUnsafeMutableBytes { read(fd, $0.baseAddress! + got, n - got) }
        if r <= 0 { return nil }
        got += r
    }
    return buf
}

func writeAll(_ fd: Int32, _ bytes: [UInt8]) -> Bool {
    var off = 0
    while off < bytes.count {
        let w = bytes.withUnsafeBytes { write(fd, $0.baseAddress! + off, bytes.count - off) }
        if w <= 0 { return false }
        off += w
    }
    return true
}

func u32(_ b: [UInt8]) -> UInt32 { b.reduce(0) { $0 << 8 | UInt32($1) } }

// Logs in to VZ's server; the connection is then past its security handshake.
func vncLogin(port: UInt16, password: String) -> Int32? {
    guard let up = connectTo("127.0.0.1", port) else { return nil }
    guard let ver = readFull(up, 12), String(bytes: ver, encoding: .ascii)?.hasPrefix("RFB 003.") == true,
          writeAll(up, Array("RFB 003.008\n".utf8)),
          let n = readFull(up, 1), n[0] > 0, let types = readFull(up, Int(n[0])), types.contains(2),
          writeAll(up, [2]), let ch = readFull(up, 16), writeAll(up, vncResponse(password, ch)),
          let res = readFull(up, 4), u32(res) == 0 else { close(up); return nil }
    return up
}

// The client's side: no authentication (the socket is the owner's alone), in its RFB version.
func vncGreet(_ c: Int32) -> Bool {
    guard writeAll(c, Array("RFB 003.008\n".utf8)), let v = readFull(c, 12),
          let minor = Int(String(bytes: v[8..<11], encoding: .ascii) ?? "") else { return false }
    if minor < 7 { return writeAll(c, [0, 0, 0, 1]) }
    guard writeAll(c, [1, 1]), let pick = readFull(c, 1), pick[0] == 1 else { return false }
    return minor < 8 || writeAll(c, [0, 0, 0, 0])
}

func vncProxy(path: String, port: UInt16, password: String) {
    unlink(path)
    let ls = unixListen(path)
    say("vnc \(path)")
    Thread.detachNewThread {
        while true {
            let c = accept(ls, nil, nil)
            if c < 0 { continue }
            Thread.detachNewThread {
                guard let up = vncLogin(port: port, password: password) else { close(c); return }
                guard vncGreet(c) else { close(c); close(up); return }
                Thread.detachNewThread { pump(c, up) }
                pump(up, c)
                close(c); close(up)
            }
        }
    }
}

func unixListen(_ path: String) -> Int32 {
    let ls = socket(AF_UNIX, SOCK_STREAM, 0)
    var a = sockaddr_un()
    a.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: a.sun_path) else { die("socket path too long: \(path)") }
    withUnsafeMutableBytes(of: &a.sun_path) { p in for (k, b) in bytes.enumerated() { p[k] = b } }
    let r = withUnsafePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(ls, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) } }
    if r != 0 { die("can't bind \(path) (\(String(cString: strerror(errno))))") }
    chmod(path, 0o600)
    listen(ls, 8)
    return ls
}

// ---- the guest's address: bootpd's leases, by MAC ------------------------------------------------

func normMac(_ s: String) -> String {
    s.lowercased().split(separator: ":").map { String(Int($0, radix: 16) ?? 0, radix: 16) }.joined(separator: ":")
}

func guestIP(mac: String) -> String? {
    guard let text = try? String(contentsOfFile: "/var/db/dhcpd_leases", encoding: .utf8) else { return nil }
    var ip: String?
    var found: String?
    for line in text.split(separator: "\n") {
        let l = line.trimmingCharacters(in: .whitespaces)
        if l.hasPrefix("ip_address=") { ip = String(l.dropFirst("ip_address=".count)) }
        if l.hasPrefix("hw_address="), let hw = l.split(separator: ",").last, normMac(String(hw)) == normMac(mac) {
            found = ip
        }
        if l == "}" { ip = nil }
    }
    return found
}

// ---- forwarding 127.0.0.1:HOST to the guest's GUEST port, over vsock -----------------------------

let relayPort: UInt32 = 7300

func pump(_ from: Int32, _ to: Int32) {
    var buf = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = read(from, &buf, buf.count)
        if n <= 0 { break }
        var off = 0
        while off < n {
            let w = buf.withUnsafeBytes { write(to, $0.baseAddress! + off, n - off) }
            if w <= 0 { shutdown(from, SHUT_RDWR); return }
            off += w
        }
    }
    shutdown(to, SHUT_WR)
}

func connectTo(_ ip: String, _ port: UInt16) -> Int32? {
    let s = socket(AF_INET, SOCK_STREAM, 0)
    var a = sockaddr_in()
    a.sin_family = sa_family_t(AF_INET)
    a.sin_port = port.bigEndian
    inet_pton(AF_INET, ip, &a.sin_addr)
    let r = withUnsafePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(s, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
    if r != 0 { close(s); return nil }
    // Keystrokes are a few bytes each: no waiting to coalesce them (Nagle with delayed ACKs
    // made typing four times slower).
    var one: Int32 = 1
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, socklen_t(MemoryLayout<Int32>.size))
    return s
}

// A connection to the guest's relay (the VM's queue is the main one); nil until it listens.
func vsockConnect(_ vm: VZVirtualMachine) -> VZVirtioSocketConnection? {
    let sem = DispatchSemaphore(value: 0)
    var out: VZVirtioSocketConnection?
    DispatchQueue.main.async {
        guard let dev = vm.socketDevices.first as? VZVirtioSocketDevice else { sem.signal(); return }
        dev.connect(toPort: relayPort) { r in
            if case .success(let c) = r { out = c }
            sem.signal()
        }
    }
    if sem.wait(timeout: .now() + 10) == .timedOut { return nil }
    return out
}

// --guest-endpoint PORT=COMMAND: the guest's way back to wjtest (as QEMU's guestfwd to
// 10.0.2.100): each connection the guest makes to the host's vsock PORT runs COMMAND (sh -c),
// the connection its standard input and output (wjtest guest-progress <ref>: progress, the
// network watch). The guest reaches it from 127.0.0.1:PORT through a relay wjtest starts
// there over SSH (recipes/macos/vsock-back.pl).
final class GuestEndpoint: NSObject, VZVirtioSocketListenerDelegate {
    let command: String
    var open: [VZVirtioSocketConnection] = []
    init(command: String) { self.command = command }

    func listener(_ listener: VZVirtioSocketListener, shouldAcceptNewConnection c: VZVirtioSocketConnection,
                  from device: VZVirtioSocketDevice) -> Bool {
        open.append(c)
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", command]
        p.standardInput = FileHandle(fileDescriptor: dup(c.fileDescriptor), closeOnDealloc: true)
        p.standardOutput = FileHandle(fileDescriptor: dup(c.fileDescriptor), closeOnDealloc: true)
        p.terminationHandler = { _ in
            DispatchQueue.main.async {
                c.close()
                self.open.removeAll { $0 === c }
            }
        }
        do { try p.run() } catch {
            say("guest endpoint: \(error)")
            c.close()
            open.removeAll { $0 === c }
            return false
        }
        return true
    }
}

func guestEndpoint(_ spec: String, vm: VZVirtualMachine) {
    guard let eq = spec.firstIndex(of: "="), let port = UInt32(spec[..<eq]) else { die("--guest-endpoint PORT=COMMAND, not \(spec)") }
    let ep = GuestEndpoint(command: String(spec[spec.index(after: eq)...]))
    keep.append(ep)
    guard let dev = vm.socketDevices.first as? VZVirtioSocketDevice else { say("guest endpoint: no socket device"); return }
    let l = VZVirtioSocketListener()
    l.delegate = ep
    keep.append(l)
    dev.setSocketListener(l, forPort: port)
    say("guest endpoint: vsock port \(port)")
}

func forward(host: UInt16, guest: UInt16, vm: VZVirtualMachine) {
    let ls = socket(AF_INET, SOCK_STREAM, 0)
    var yes: Int32 = 1
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
    var a = sockaddr_in()
    a.sin_family = sa_family_t(AF_INET)
    a.sin_port = host.bigEndian
    a.sin_addr.s_addr = inet_addr("127.0.0.1")
    let b = withUnsafePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(ls, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
    if b != 0 { die("can't listen on 127.0.0.1:\(host) (\(String(cString: strerror(errno))))") }
    listen(ls, 16)
    say("forward 127.0.0.1:\(host) -> guest:\(guest)")
    Thread.detachNewThread {
        while true {
            let c = accept(ls, nil, nil)
            if c < 0 { continue }
            Thread.detachNewThread {
                // Until the guest's relay listens: closed at once, as QEMU's forward does before
                // the guest boots (wjtest waits for SSH either way).
                guard let conn = vsockConnect(vm) else { close(c); return }
                let g = conn.fileDescriptor
                guard writeAll(g, Array("\(guest)\n".utf8)) else { close(c); conn.close(); return }
                Thread.detachNewThread { pump(c, g) }
                pump(g, c)
                close(c)
                conn.close()
            }
        }
    }
}

// ---- a blocked network: the card's frames, read here and captured ----------------------------

final class Frames {
    let fd: Int32                                     // this side of the card's socket pair
    let attachment: VZFileHandleNetworkDeviceAttachment
    var captures: [String: (fd: Int32, snap: Int)] = [:]
    let lock = NSLock()

    init() {
        var fds: [Int32] = [0, 0]
        guard socketpair(AF_UNIX, SOCK_DGRAM, 0, &fds) == 0 else { die("socketpair: \(errno)") }
        // As Apple advises for this attachment: a receive buffer four times the send buffer.
        var snd: Int32 = 1 << 20, rcv: Int32 = 4 << 20
        for f in fds {
            setsockopt(f, SOL_SOCKET, SO_SNDBUF, &snd, socklen_t(MemoryLayout<Int32>.size))
            setsockopt(f, SOL_SOCKET, SO_RCVBUF, &rcv, socklen_t(MemoryLayout<Int32>.size))
        }
        fd = fds[0]
        attachment = VZFileHandleNetworkDeviceAttachment(fileHandle: FileHandle(fileDescriptor: fds[1], closeOnDealloc: true))
    }

    // Each frame the guest sends: to the captures, then dropped (nothing answers).
    func start() {
        Thread.detachNewThread {
            var buf = [UInt8](repeating: 0, count: 65536)
            while true {
                let n = recv(self.fd, &buf, buf.count, 0)
                if n < 0 { if errno == EINTR { continue }; return }
                if n == 0 { continue }
                self.record(buf, n)
            }
        }
    }

    func record(_ buf: [UInt8], _ n: Int) {
        var tv = timeval()
        gettimeofday(&tv, nil)
        lock.lock()
        defer { lock.unlock() }
        for (_, c) in captures {
            let incl = c.snap > 0 ? min(n, c.snap) : n
            // One write per frame: header and bytes together, so a reader never sees half.
            var rec = [UInt32(tv.tv_sec), UInt32(tv.tv_usec), UInt32(incl), UInt32(n)].withUnsafeBytes { Data($0) }
            rec.append(contentsOf: buf[0..<incl])
            _ = rec.withUnsafeBytes { write(c.fd, $0.baseAddress!, rec.count) }
        }
    }

    // A pcap file (microseconds, Ethernet), written as frames come.
    func add(id: String, path: String, snap: Int) -> String? {
        let f = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0o600)
        if f < 0 { return "can't write \(path): \(String(cString: strerror(errno)))" }
        let header = [UInt32(0xA1B2_C3D4), UInt32(2 | (4 << 16)), 0, 0, UInt32(snap > 0 ? snap : 262144), 1]
            .withUnsafeBytes { Data($0) }
        _ = header.withUnsafeBytes { write(f, $0.baseAddress!, header.count) }
        lock.lock()
        if let old = captures[id] { close(old.fd) }
        captures[id] = (f, snap)
        lock.unlock()
        return nil
    }

    func remove(id: String) -> Bool {
        lock.lock()
        defer { lock.unlock() }
        guard let c = captures.removeValue(forKey: id) else { return false }
        close(c.fd)
        return true
    }

    func ids() -> [String] {
        lock.lock()
        defer { lock.unlock() }
        return Array(captures.keys).sorted()
    }
}

// ---- the control socket -----------------------------------------------------------------------

final class Control {
    let vm: VZVirtualMachine
    let mac: String
    let frames: Frames?
    let config: VZVirtualMachineConfiguration
    init(vm: VZVirtualMachine, mac: String, frames: Frames?, config: VZVirtualMachineConfiguration) {
        self.vm = vm; self.mac = mac; self.frames = frames; self.config = config
    }

    // Whether this machine's state can be saved (macOS 14+): Virtualization.framework names the
    // device that can't be, instead of the machine stopping half-way through a save.
    func saveRefusal() -> String? {
        if #available(macOS 14.0, *) {
            do { try config.validateSaveRestoreSupport() } catch { return "\(error)" }
            return nil
        }
        return "saving state needs macOS 14"
    }

    func listen(path: String) {
        unlink(path)
        let ls = unixListen(path)
        Thread.detachNewThread {
            while true {
                let c = accept(ls, nil, nil)
                if c < 0 { continue }
                Thread.detachNewThread { self.serve(c) }
            }
        }
    }

    func reply(_ c: Int32, _ obj: [String: Any]) {
        let data = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data("{}".utf8)
        _ = data.withUnsafeBytes { write(c, $0.baseAddress!, data.count) }
        _ = "\n".withCString { write(c, $0, 1) }
    }

    func serve(_ c: Int32) {
        var line = Data()
        var byte: UInt8 = 0
        while read(c, &byte, 1) == 1 {
            if byte != 10 { line.append(byte); continue }
            let msg = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] ?? [:]
            line.removeAll()
            let sem = DispatchSemaphore(value: 0)
            var out: [String: Any] = [:]
            DispatchQueue.main.async {
                self.handle(msg) { out = $0; sem.signal() }
            }
            sem.wait()
            reply(c, out)
        }
        close(c)
    }

    func handle(_ msg: [String: Any], _ done: @escaping ([String: Any]) -> Void) {
        switch msg["cmd"] as? String ?? "" {
        case "state":
            done(["state": stateName(vm.state)])
        case "ip":
            done(["ip": guestIP(mac: mac) ?? NSNull(), "mac": mac])
        case "captures":
            done(["ids": frames?.ids() ?? [], "network": frames == nil ? "nat" : "off"])
        case "capture":
            guard let frames else { done(["error": "the network goes through Apple's NAT: its packets can't be captured here"]); return }
            guard let id = msg["id"] as? String, let file = msg["file"] as? String else { done(["error": "capture needs an id and a file"]); return }
            if let err = frames.add(id: id, path: file, snap: msg["snap"] as? Int ?? 0) { done(["error": err]) } else { done(["ok": true]) }
        case "uncapture":
            guard let id = msg["id"] as? String, frames?.remove(id: id) == true else { done(["error": "no such capture"]); return }
            done(["ok": true])
        case "stop":
            // The guest's own shutdown (as a power button press); "kill" when it doesn't come.
            do { try vm.requestStop(); done(["ok": true]) } catch { done(["error": "\(error)"]) }
        case "kill":
            vm.stop { err in done(err == nil ? ["ok": true] : ["error": "\(err!)"]) ; exit(0) }
        case "savable":
            done(saveRefusal().map { ["error": $0] } ?? ["ok": true])
        case "save":
            guard let path = msg["path"] as? String else { done(["error": "save needs a path"]); return }
            if let why = saveRefusal() { done(["error": "can't be saved: \(why)"]); return }
            if let v = vncServer as? NSObject {
                _ = v.perform(NSSelectorFromString("stop"))
                vncServer = nil
            }
            if #available(macOS 14.0, *) {
                vm.pause { r in
                    if case .failure(let e) = r { done(["error": "pause: \(describe(e))"]); return }
                    self.vm.saveMachineStateTo(url: URL(fileURLWithPath: path)) { err in
                        if let err { done(["error": "save: \(describe(err))"]); return }
                        done(["ok": true])
                        self.vm.stop { _ in exit(0) }
                    }
                }
            } else { done(["error": "saving state needs macOS 14"]) }
        default:
            done(["error": "unknown command"])
        }
    }
}

func stateName(_ s: VZVirtualMachine.State) -> String {
    switch s {
    case .stopped: return "stopped"
    case .running: return "running"
    case .paused: return "paused"
    case .error: return "error"
    case .starting: return "starting"
    case .pausing: return "pausing"
    case .resuming: return "resuming"
    case .stopping: return "stopping"
    case .saving: return "saving"
    case .restoring: return "restoring"
    @unknown default: return "unknown"
    }
}

final class Watcher: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ vm: VZVirtualMachine) { say("stopped"); exit(0) }
    func virtualMachine(_ vm: VZVirtualMachine, didStopWithError error: Error) { say("error \(describe(error))"); exit(2) }
}

// ---- commands ------------------------------------------------------------------------------------

switch command {
case "latest":
    VZMacOSRestoreImage.fetchLatestSupported { r in
        switch r {
        case .success(let img):
            let v = img.operatingSystemVersion
            say("\(img.url.absoluteString) \(v.majorVersion).\(v.minorVersion).\(v.patchVersion) \(img.buildVersion)")
            exit(img.mostFeaturefulSupportedConfiguration == nil ? 3 : 0)
        case .failure(let e):
            die("no restore image: \(e)")
        }
    }
    dispatchMain()

case "create":
    let ipsw = URL(fileURLWithPath: need("ipsw"))
    let m = Machine(dir: URL(fileURLWithPath: need("dir")))
    let gib = UInt64(opt("disk-gib") ?? "64") ?? 64
    try? FileManager.default.createDirectory(at: m.dir, withIntermediateDirectories: true)
    VZMacOSRestoreImage.load(from: ipsw) { r in
        guard case .success(let img) = r else { die("can't read \(ipsw.path): \(r)") }
        guard let req = img.mostFeaturefulSupportedConfiguration else { die("this Mac can't run that macOS") }
        DispatchQueue.main.async {
            do {
                let platform = VZMacPlatformConfiguration()
                platform.hardwareModel = req.hardwareModel
                platform.machineIdentifier = VZMacMachineIdentifier()
                platform.auxiliaryStorage = try VZMacAuxiliaryStorage(creatingStorageAt: m.aux, hardwareModel: req.hardwareModel,
                                                                      options: [.allowOverwrite])
                try req.hardwareModel.dataRepresentation.write(to: m.hw)
                try platform.machineIdentifier.dataRepresentation.write(to: m.id)
                try sparseDisk(m.disk, gib: gib)
                let cpus = max(req.minimumSupportedCPUCount, Int(opt("cpus") ?? "4") ?? 4)
                let mem = max(req.minimumSupportedMemorySize, (UInt64(opt("memory-mib") ?? "8192") ?? 8192) << 20)
                let c = try macConfig(m, platform: platform, cpus: cpus, memory: mem, mac: nil)
                try c.validate()
                let vm = VZVirtualMachine(configuration: c)
                let installer = VZMacOSInstaller(virtualMachine: vm, restoringFromImageAt: ipsw)
                var last = -1
                let obs = installer.progress.observe(\.fractionCompleted) { p, _ in
                    let pct = Int(p.fractionCompleted * 100)
                    if pct != last { last = pct; say(String(format: "progress %.2f", p.fractionCompleted)) }
                }
                let v = img.operatingSystemVersion
                say("installing macOS \(v.majorVersion).\(v.minorVersion).\(v.patchVersion) (\(img.buildVersion))")
                installer.install { r in
                    _ = obs
                    switch r {
                    case .success: say("installed"); exit(0)
                    case .failure(let e): die("install: \(e)")
                    }
                }
            } catch { die("\(error)") }
        }
    }
    dispatchMain()

case "run":
    let m = Machine(dir: URL(fileURLWithPath: need("dir")))
    guard let hw = VZMacHardwareModel(dataRepresentation: (try? Data(contentsOf: m.hw)) ?? Data()),
          let id = VZMacMachineIdentifier(dataRepresentation: (try? Data(contentsOf: m.id)) ?? Data()) else {
        die("\(m.dir.path): no hardware-model or machine-id (made by create)")
    }
    let platform = VZMacPlatformConfiguration()
    platform.hardwareModel = hw
    platform.machineIdentifier = id
    platform.auxiliaryStorage = VZMacAuxiliaryStorage(url: m.aux)
    let mac = opt("mac") ?? VZMACAddress.randomLocallyAdministered().string
    let frames: Frames? = opt("network") == "off" ? Frames() : nil
    if let frames {
        keep.append(frames)
        if let f = opt("capture"), let err = frames.add(id: "wjtest-netwatch", path: f, snap: 1514) { die(err) }
        frames.start()
    }
    let config: VZVirtualMachineConfiguration
    do {
        config = try macConfig(m, platform: platform, cpus: Int(opt("cpus") ?? "4") ?? 4,
                               memory: (UInt64(opt("memory-mib") ?? "8192") ?? 8192) << 20, mac: mac,
                               attachment: frames?.attachment ?? VZNATNetworkDeviceAttachment(),
                               suspendable: flags.contains("suspendable") || opt("restore") != nil,
                               sound: flags.contains("sound"))
        try config.validate()
    } catch { die("config: \(error)") }
    let vm = VZVirtualMachine(configuration: config)
    let watcher = Watcher()
    vm.delegate = watcher
    keep.append(watcher)
    keep.append(vm)
    if let pid = opt("pid") { try? "\(getpid())\n".write(toFile: pid, atomically: true, encoding: .utf8) }
    let control = Control(vm: vm, mac: mac, frames: frames, config: config)
    keep.append(control)
    control.listen(path: need("control"))
    for f in opts["forward"] ?? [] {
        let p = f.split(separator: ":")
        guard p.count == 2, let h = UInt16(p[0]), let g = UInt16(p[1]) else { die("--forward HOST:GUEST, not \(f)") }
        forward(host: h, guest: g, vm: vm)
    }
    let started: (Error?) -> Void = { err in
        if let err { die("start: \(err)") }
        say("running mac \(mac)")
        for spec in opts["guest-endpoint"] ?? [] { guestEndpoint(spec, vm: vm) }
        if let path = opt("vnc-socket") {
            let port = freePort(), pw = randomPassword()
            vncServer = startVNC(vm, port: port, password: pw)
            if vncServer != nil { vncProxy(path: path, port: port, password: pw) }
        }
    }
    if let state = opt("restore") {
        if #available(macOS 14.0, *) {
            vm.restoreMachineStateFrom(url: URL(fileURLWithPath: state)) { err in
                if let err { die("restore: \(err)", code: 4) }
                vm.resume { r in
                    if case .failure(let e) = r { die("resume: \(e)") }
                    started(nil)
                }
            }
        } else { die("restoring state needs macOS 14") }
    } else {
        let o = VZMacOSVirtualMachineStartOptions()
        o.startUpFromMacOSRecovery = flags.contains("recovery")
        // First boot of a new macOS 27+ guest on a macOS 27+ host: its user made, logged in
        // automatically and Remote Login on, by Virtualization.framework (no Setup Assistant).
        if let user = opt("provision-user") {
            #if compiler(>=6.4)
            if #available(macOS 27, *) {
                let p = VZMacGuestProvisioningOptions()
                p.username = user
                p.password = need("provision-password")
                p.fullName = opt("provision-name") ?? user
                p.logsInAutomatically = true
                p.enablesRemoteLogin = true
                do {
                    try p.validate()
                    try o.setGuestProvisioning(p)
                } catch { die("provisioning \(user): \(error)") }
            } else { die("--provision-user needs a Mac on macOS 27 or newer") }
            #else
            die("--provision-user needs wjtest-vz built with Swift 6.4 or newer (the macOS 27 SDK) for \(user)")
            #endif
        }
        vm.start(options: o, completionHandler: started)
    }
    signal(SIGTERM, SIG_IGN)
    let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    term.setEventHandler { try? vm.requestStop() }
    term.resume()
    keep.append(term as AnyObject)
    // A backstop to the delegate: the process ends with the VM, however it stopped.
    let poll = DispatchSource.makeTimerSource(queue: .main)
    poll.schedule(deadline: .now() + 5, repeating: 2)
    poll.setEventHandler {
        switch vm.state {
        case .stopped: say("stopped"); exit(0)
        case .error: say("error"); exit(2)
        default: break
        }
    }
    poll.resume()
    keep.append(poll as AnyObject)
    dispatchMain()

default:
    die("wjtest-vz latest|create|run ...")
}
