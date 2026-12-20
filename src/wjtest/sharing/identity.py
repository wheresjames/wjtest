"""The daemon's identity and the TLS between daemons.

Every daemon has an ECDSA P-256 key and a self-signed certificate in WJTEST_HOME/identity/
(daemon.key 0600, daemon.crt). There is no certificate authority: each side pins the
other's certificate, like SSH's known_hosts and authorized_keys. A fingerprint is the
SHA-256 of the certificate's DER encoding, in hex.

- A node trusts exactly the certificates of the computers paired with it. Python's ssl
  verifies a client certificate only against a trust list, so the node keeps each computer's
  certificate, not just its fingerprint (pairing sends it).
- A computer trusts exactly the node's certificate, delivered by pairing (checked against
  the pairing code's fingerprint, or by the verification code both sides compare), and skips
  host names: the fingerprint is the identity, not the name.
- TLS 1.3 only, both ways.

The certificates are their own trust anchors, so they carry what OpenSSL's strict checks
want of one (CA:TRUE with path length 0, keyCertSign, subject and authority key ids).
Checked by tests/test_tls.py.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import socket
import ssl
from pathlib import Path

from .. import config, ui

CERT_DAYS = 3650
TOKEN_PREFIX = "wjtest-cert:"
PAIR_PREFIX = "wjtest-pair:"              # a pairing code
CODE_PREFIXES = (PAIR_PREFIX, "wjtest-invite:")     # and an invite code, from before pairing
FP_RE = re.compile(r"^[0-9a-f]{64}$")


# ---- fingerprints ----------------------------------------------------------------------------

def fingerprint_der(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def pem_to_der(pem: str) -> bytes:
    return ssl.PEM_cert_to_DER_cert(pem)


def der_to_pem(der: bytes) -> str:
    return ssl.DER_cert_to_PEM_cert(der)


def fingerprint_pem(pem: str) -> str:
    return fingerprint_der(pem_to_der(pem))


def normalize_fp(s: str) -> str:
    """'SHA256:AB:CD:...', 'ab cd ...' or 'abcd...' -> 64 lowercase hex digits."""
    t = s.strip().lower()
    t = t.removeprefix("sha256:").replace(":", "").replace(" ", "")
    if not FP_RE.match(t):
        ui.die(f"not a certificate fingerprint: {s} (64 hex digits, from `wjtest id`)")
    return t


def is_fp(s: str) -> bool:
    try:
        normalize_fp(s)
        return True
    except ui.Fatal:
        return False


def show_fp(fp: str) -> str:
    """For people: SHA256 in groups of four."""
    return " ".join(fp[i:i + 4] for i in range(0, len(fp), 4))


def cert_token(pem: str) -> str:
    """A certificate as one line (wjtest id --cert)."""
    return TOKEN_PREFIX + base64.urlsafe_b64encode(pem_to_der(pem)).decode().rstrip("=")


def read_cert_arg(arg: str) -> str:
    """--cert: a `wjtest id --cert` token, or a PEM file. Returns the PEM."""
    a = arg.strip()
    if a.startswith(TOKEN_PREFIX):
        b = a[len(TOKEN_PREFIX):]
        try:
            der = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4))
            pem = der_to_pem(der)
            load_cert(pem)
        except (ValueError, TypeError):
            ui.die("that certificate token is damaged (copy the whole line from `wjtest id --cert`)")
        return pem
    p = Path(a).expanduser()
    if p.is_file():
        text = p.read_text()
        if "BEGIN CERTIFICATE" in text:
            return text
        ui.die(f"{p} holds no PEM certificate")
    if is_fp(a):
        ui.die("a fingerprint alone isn't enough: the node verifies the certificate itself. On the dev "
               "box, `wjtest id --cert` prints it as one line; pass that line to --cert")
    ui.die(f"--cert: a `wjtest id --cert` line or a PEM file, not {a[:40]}")


def load_cert(pem: str):
    from cryptography import x509
    return x509.load_pem_x509_certificate(pem.encode())


# ---- the daemon's own key and certificate ---------------------------------------------------

class Identity:
    def __init__(self, layout: config.Layout):
        self.layout = layout
        self.dir = layout.identity
        self.key = self.dir / "daemon.key"
        self.cert = self.dir / "daemon.crt"

    def exists(self) -> bool:
        return self.key.is_file() and self.cert.is_file()

    def ensure(self) -> Identity:
        if not self.exists():
            self.generate()
        return self

    def generate(self) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        self.dir.mkdir(parents=True, exist_ok=True)
        from .. import util
        util.make_private(self.dir)                 # 0700, or an ACL on Windows (its keys inherit it)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"wjtestd {socket.gethostname()}"[:64])])
        now = dt.datetime.now(dt.UTC)
        ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=CERT_DAYS))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, content_commitment=False,
                                             key_encipherment=False, data_encipherment=False, key_agreement=False,
                                             crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH,
                                                      ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
                .add_extension(ski, critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("wjtestd")]), critical=False)
                .sign(key, hashes.SHA256()))
        tmp_key = self.key.with_suffix(".key.new")
        tmp_cert = self.cert.with_suffix(".crt.new")
        fd = os.open(tmp_key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        tmp_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        os.replace(tmp_key, self.key)
        os.replace(tmp_cert, self.cert)

    def rotate(self) -> tuple[str, str]:
        """A new key and certificate; returns (old, new) fingerprints. The old pair is kept as
        daemon.key.old/.crt.old until the next rotation."""
        old = self.fingerprint if self.exists() else ""
        if self.exists():
            os.replace(self.key, self.key.with_suffix(".key.old"))
            os.replace(self.cert, self.cert.with_suffix(".crt.old"))
        self.generate()
        return old, self.fingerprint

    @property
    def pem(self) -> str:
        return self.cert.read_text()

    @property
    def fingerprint(self) -> str:
        return fingerprint_pem(self.pem)

    # ---- TLS contexts -----------------------------------------------------------------------
    def server_context(self, trusted_pems: list[str]) -> ssl.SSLContext:
        """The main listener: TLS 1.3, a client certificate required, trusting exactly these."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(self.cert, self.key)
        ctx.verify_mode = ssl.CERT_REQUIRED
        if trusted_pems:
            ctx.load_verify_locations(cadata="".join(trusted_pems))
        return ctx

    def enrol_context(self) -> ssl.SSLContext:
        """The enrolment listener: server-authenticated only (the invite's secret does the rest)."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(self.cert, self.key)
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    # ---- the web UI on the local network (daemon/lan.py) ----------------------------------------
    @property
    def lan_key(self) -> Path:
        return self.dir / "lan-ui.key"

    @property
    def lan_cert(self) -> Path:
        return self.dir / "lan-ui.crt"

    def lan_context(self, addresses: list[str]) -> ssl.SSLContext:
        """The LAN UI's listener: a server certificate for this machine's addresses and names,
        issued by the daemon's identity (a website's certificate can't be a CA's: browsers refuse
        that outright), sent with the identity so a device that trusts it validates the chain."""
        self.ensure_lan_cert(addresses)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.lan_cert, self.lan_key)
        return ctx

    @property
    def lan_fingerprint(self) -> str:
        """The LAN UI certificate's SHA-256 (what a browser shows for it): of the first one in
        the file, which also holds the identity that issued it."""
        if not self.lan_cert.is_file():
            return ""
        first = self.lan_cert.read_text().split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
        return fingerprint_pem(first)

    def ensure_lan_cert(self, addresses: list[str]) -> bool:
        """Issued again when it's missing, within 30 days of its end, or doesn't cover one of
        the addresses (a new network). True if it was."""
        import ipaddress

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        self.ensure()
        host = socket.gethostname()
        ips = sorted({*addresses, "127.0.0.1"})
        if self.lan_cert.is_file() and self.lan_key.is_file():
            try:
                old = x509.load_pem_x509_certificate(self.lan_cert.read_bytes())
                san = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                have = {str(a) for a in san.get_values_for_type(x509.IPAddress)}
                fresh = old.not_valid_after_utc - dt.datetime.now(dt.UTC) > dt.timedelta(days=30)
                if fresh and set(ips) <= have:
                    return False
            except (ValueError, x509.ExtensionNotFound):
                pass
        ca = x509.load_pem_x509_certificate(self.cert.read_bytes())
        ca_key = serialization.load_pem_private_key(self.key.read_bytes(), password=None)
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC)
        names = [x509.DNSName(n) for n in dict.fromkeys([host, f"{host}.local", "localhost", "wjtestd"]) if n]
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"wjtest on {host}"[:64])]))
                .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                # Browsers take at most 398 days for a server certificate.
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=396))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=False, content_commitment=False,
                                             key_encipherment=False, data_encipherment=False, key_agreement=False,
                                             crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName(names + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]),
                               critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        fd = os.open(self.lan_key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        self.lan_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + self.cert.read_bytes())
        return True

    def client_context(self, node_pem: str) -> ssl.SSLContext:
        """To a node: present this computer's certificate, trust only the node's pinned one, no host names."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=node_pem)
        ctx.load_cert_chain(self.cert, self.key)
        return ctx


class ReloadableServer:
    """A server SSLContext whose trust list can change without restarting the listener.

    The listener keeps one *front* context. Its SNI callback (OpenSSL calls it for every
    handshake, with or without a server name) switches the connection to the current
    context, which holds the current trust list. The front context trusts nothing, so a
    handshake that somehow skipped the switch fails. Existing connections are not
    affected: the daemon closes those of a revoked certificate itself.
    """

    def __init__(self, identity: Identity, trusted_pems: list[str]):
        self.identity = identity
        self.current = identity.server_context(trusted_pems)
        self.front = identity.server_context([])
        self.front.sni_callback = self._pick

    def _pick(self, sslobj, _name, _ctx):
        sslobj.context = self.current
        return None

    def reload(self, trusted_pems: list[str]) -> None:
        self.current = self.identity.server_context(trusted_pems)

    def rotated(self, trusted_pems: list[str]) -> None:
        """After `wjtest cert rotate`: the new certificate, for new connections."""
        self.reload(trusted_pems)
        # The listener holds the front object; it presents the certificate before the switch.
        self.front.load_cert_chain(self.identity.cert, self.identity.key)


def peer_fingerprint(transport) -> str | None:
    """The fingerprint of the client certificate on a TLS connection, if any."""
    if transport is None:
        return None
    so = transport.get_extra_info("ssl_object")
    if so is None:
        return None
    der = so.getpeercert(binary_form=True)
    return fingerprint_der(der) if der else None


def fetch_peer_cert(address: str, timeout: float = 10, identity: Identity | None = None) -> str:
    """The certificate a node presents, unverified (the caller compares its fingerprint)."""
    host, port = split_address(address)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if identity is not None:
        ctx.load_cert_chain(identity.cert, identity.key)
    with socket.create_connection((host, port), timeout=timeout) as s, \
            ctx.wrap_socket(s, server_hostname="wjtestd") as t:
        der = t.getpeercert(binary_form=True)
    return der_to_pem(der)


def split_address(address: str, default_port: int = 7311) -> tuple[str, int]:
    a = address.strip()
    if a.startswith("["):   # [v6]:port
        host, _, rest = a[1:].partition("]")
        return host, int(rest.lstrip(":") or default_port)
    if a.count(":") == 1:
        host, port = a.split(":")
        return host, int(port)
    return a, default_port


def join_address(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


# ---- pairing codes ---------------------------------------------------------------------------

def is_code(text: str) -> bool:
    return (text or "").strip().startswith(CODE_PREFIXES)


def make_invite(*, node: str, address: str, enrol_port: int, fingerprint: str, secret: str, user: str = "") -> str:
    """A pairing code: the node, its address and pairing port, its fingerprint, and the secret."""
    data = {"v": 1, "n": node, "a": address, "e": enrol_port, "f": fingerprint, "s": secret, "u": user}
    raw = json.dumps(data, separators=(",", ":")).encode()
    return PAIR_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def read_invite(code: str) -> dict:
    c = code.strip()
    prefix = next((p for p in CODE_PREFIXES if c.startswith(p)), None)
    if not prefix:
        ui.die(f"not a wjtest pairing code (it starts with {PAIR_PREFIX})")
    b = c[len(prefix):]
    try:
        data = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
    except (ValueError, TypeError):
        ui.die("that pairing code is damaged (copy the whole line)")
    if data.get("v") != 1 or not all(k in data for k in ("n", "a", "e", "f", "s")):
        ui.die("this pairing code is from another wjtest version")
    data["f"] = normalize_fp(data["f"])
    return data


def verification_code(node_fp: str, device_fp: str) -> str:
    """The 6-digit code both sides of a pairing request show: made from the
    node's and the device's certificate fingerprints, so a machine in the middle, which shows each
    side a certificate of its own, makes the two sides show different codes."""
    import hashlib
    h = hashlib.sha256(f"wjtest-request|{normalize_fp(node_fp)}|{normalize_fp(device_fp)}".encode()).digest()
    n = int.from_bytes(h[:8], "big") % 1_000_000
    return f"{n // 1000:03d} {n % 1000:03d}"
