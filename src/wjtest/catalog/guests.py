"""Guests (machines), their images, layers and instances.

A guest is a machine definition (machines.py) read as GUEST_* settings.

    images/<guest>/<version>/      base.qcow2, OVMF_VARS.base.fd, tpm.base/, image.json, logs,
                                   setup/ (the setup layer; absent in flat images)
    images/<guest>/current         symlink to the version new instances start from
    layers/<guest>/<key>/          a project layer (disk.qcow2, OVMF_VARS.fd, tpm/, layer.json)
    instances/<guest>/default/     disk.qcow2 (overlay on the top layer), OVMF_VARS.fd, tpm/,
                                   instance.json, and while running: pid, port, qmp.sock, logs
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import config
from . import machines
from .. import ui

DEFAULTS = {
    "GUEST_OS": "linux", "GUEST_MEMORY": "", "GUEST_IMAGE_URL": "", "GUEST_IMAGE_INDEX": "",
    "GUEST_IMAGE_PATTERN": "", "GUEST_EVAL_DAYS": "", "GUEST_SESSION_X11": "", "GUEST_SESSION_WAYLAND": "",
    "GUEST_SESSION_DEFAULT": "", "GUEST_DESKTOP": "", "GUEST_DM": "", "GUEST_FAMILY": "", "GUEST_DESC": "",
    "GUEST_DISK": "", "GUEST_REPOS": "", "GUEST_CPUS": "", "GUEST_ARCH": "",
}


def names() -> list[str]:
    return machines.names()


@dataclass
class Guest:
    name: str
    conf: dict[str, str]
    layout: config.Layout
    instance_name: str = "default"
    # A build's temporary instance lives in the layer it builds (layers.py), not in instances/.
    instance_dir: Path | None = field(default=None, repr=False)

    def __getitem__(self, key: str) -> str:
        return self.conf.get(key, "")

    @property
    def os(self) -> str:
        return self.conf["GUEST_OS"]

    @property
    def windows(self) -> bool:
        return self.os == "windows"

    @property
    def macos(self) -> bool:
        """A macOS machine: Virtualization.framework's (providers/vz.py), its disk a directory."""
        return self.os == "macos"

    @property
    def physical(self) -> bool:
        """A real computer over SSH (kind = "ssh": providers/physical.py), not a VM: no images,
        layers or disks; its one instance is the time someone holds it."""
        return self.conf.get("GUEST_KIND") == "ssh"

    @property
    def shared_with(self) -> list[str]:
        """A physical machine's: the node's users who may lease it from elsewhere (share = [...])."""
        return [u for u in (self.conf.get("GUEST_SHARE") or "").split(",") if u] if self.physical else []

    @property
    def ssh_host(self) -> str:
        """Where its SSH answers: a physical machine's address, a VM's forwarded port here."""
        return (self.conf.get("GUEST_ADDRESS") or "127.0.0.1") if self.physical else "127.0.0.1"

    @property
    def ssh_user(self) -> str:
        return (self.conf.get("GUEST_USER") or "tester") if self.physical else "tester"

    def usable(self) -> bool:
        """Something to start instances of: a physical machine always, a VM once it's built."""
        return self.physical or self.image() is not None

    @property
    def arch(self) -> str:
        """The guest's CPU: x86_64 (the default) or aarch64."""
        return self.conf.get("GUEST_ARCH") or "x86_64"

    @property
    def desc(self) -> str:
        return self.conf.get("GUEST_DESC", "")

    # ---- images ------------------------------------------------------------------------
    @property
    def images_dir(self) -> Path:
        return self.layout.images / self.name

    @property
    def current_link(self) -> Path:
        return self.images_dir / "current"

    def image(self) -> Path | None:
        """The image new instances start from, if one is provisioned."""
        link = self.current_link
        if link.exists() and has_base(link):
            return link.resolve()
        return None

    def usable_versions(self) -> list[Path]:
        """The image versions new VMs could start from, oldest first: built to the end (a base,
        its record, its setup when it has one), not failed or stopped half-way."""
        from . import layers
        if not self.images_dir.is_dir():
            return []
        out = []
        for v in self.images_dir.iterdir():
            if v.is_symlink() or not v.is_dir() or not has_base(v) or not (v / "image.json").is_file():
                continue
            if (v / "base.failed.qcow2").exists() or (v / "setup.failed").exists():
                continue
            s = layers.setup_of(v)
            if (v / "setup").exists() and not (s and s.disk.is_file()):
                continue
            out.append(v)
        return sorted(out, key=layers.version_key)

    def make_current(self, version: str) -> Path:
        """Make current: new VMs and project layers start from `version` from now on.
        VMs made from another version keep theirs until reset. Returns the version's directory."""
        v = self.images_dir / version
        if "/" in version or version.startswith(".") or v not in self.usable_versions():
            ui.die(f"{self.name} has no finished version {version} "
                   f"(finished: {', '.join(x.name for x in self.usable_versions()) or 'none'})")
        link = self.current_link
        tmp = link.with_name(".current.tmp")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(v.name)
        tmp.replace(link)                     # at once: never without a current version
        return v

    def image_meta(self, image: Path | None = None) -> dict:
        image = image or self.image()
        if not image:
            return {}
        try:
            return json.loads((image / "image.json").read_text())
        except (OSError, ValueError):
            return {}

    def expires(self) -> str | None:
        meta = self.image_meta()
        if meta.get("expires"):
            return meta["expires"]
        days = self.conf.get("GUEST_EVAL_DAYS")
        if days and meta.get("created"):
            d = dt.date.fromisoformat(meta["created"]) + dt.timedelta(days=int(days))
            return d.isoformat()
        return None

    # ---- the instance ------------------------------------------------------------------
    @property
    def ref(self) -> str:
        return self.name if self.instance_name == "default" else f"{self.name}/{self.instance_name}"

    @property
    def slug(self) -> str:
        """The ref as a file name: <guest> or <guest>@<instance>."""
        return self.ref.replace("/", "@")

    @property
    def is_default(self) -> bool:
        """The VM named `default`: an ordinary kept VM with two conventions: a bare machine name means it (and makes it on first use), and its reset goes
        to the current image rather than the layer it was made on."""
        return self.instance_name == "default"

    @property
    def life(self) -> str:
        """kept, temporary or readonly (instance.json); without a record, the default VM's is kept
        and others' temporary."""
        return self.life_in(self.instance_meta())

    def life_in(self, meta: dict) -> str:
        """life, from an instance.json already read."""
        return meta.get("life") or ("kept" if self.is_default else "temporary")

    @property
    def vnc(self) -> Path:
        return self.instance / "vnc.sock"

    @property
    def instance(self) -> Path:
        return self.instance_dir or self.layout.instances / self.name / self.instance_name

    def instance_meta(self) -> dict:
        try:
            return json.loads((self.instance / "instance.json").read_text())
        except (OSError, ValueError):
            return {}

    @property
    def disk(self) -> Path:
        if self.macos:
            return self.instance / "vm" / "disk.raw"     # an APFS clone of the image's (vz.py)
        return self.instance / "disk.qcow2"

    @property
    def vars(self) -> Path:
        return self.instance / "OVMF_VARS.fd"

    @property
    def tpm(self) -> Path:
        return self.instance / "tpm"

    @property
    def pid_file(self) -> Path:
        return self.instance / "pid"

    @property
    def port_file(self) -> Path:
        return self.instance / "port"

    @property
    def qmp(self) -> Path:
        return self.instance / "qmp.sock"

    @property
    def console_log(self) -> Path:
        return self.instance / "console.log"

    @property
    def qemu_log(self) -> Path:
        return self.instance / "qemu.log"

    @property
    def up_file(self) -> Path:
        """A physical machine's instance is up (held for tests) while this file is there."""
        return self.instance / "up"

    def port(self) -> int:
        if self.physical:
            try:
                return int(self.conf.get("GUEST_PORT") or 22)
            except ValueError:
                ui.die(f"{self.name}: port = {self.conf.get('GUEST_PORT')!r} (a number)")
        try:
            return int(self.port_file.read_text().strip())
        except (OSError, ValueError):
            ui.die(f"{self.name}: no SSH port recorded (is it running?)")


def has_base(image: Path) -> bool:
    """An image version's base disk is there: base.qcow2 (QEMU's), base.vz/ (a macOS image's)."""
    return (image / "base.qcow2").is_file() or (image / "base.vz" / "disk.raw").is_file()


INSTANCE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


def stop_note(meta: dict, now: float | None = None, verb: str = "stopped") -> str:
    """When and why a VM last stopped, from its instance.json (the daemon's last_stop): "stopped
    at 11:02: idle", or "" when nothing was recorded. verb: "ended" for a lease."""
    stop = meta.get("last_stop") or {}
    if not stop.get("at"):
        return ""
    at = dt.datetime.fromtimestamp(stop["at"])
    today = dt.datetime.fromtimestamp(now) if now else dt.datetime.now()
    when = at.strftime("%H:%M") if at.date() == today.date() else at.strftime("%b %d %H:%M")
    return f"{verb} at {when}: {stop.get('reason') or 'released'}"


def split_ref(ref: str) -> tuple[str, str]:
    """'<guest>' is the guest's default instance; '<guest>/<instance>' a named one (a lease's)."""
    name, _, inst = ref.partition("/")
    return name, inst or "default"


def load(ref: str | None, layout: config.Layout) -> Guest:
    if not ref:
        ui.die(f"which machine? ({' '.join(names())})")
    name, inst = split_ref(ref)
    from . import aliases
    if inst != "default" and name in aliases.layer_aliases():
        from . import vmenvs                        # <alias of a layer>/<instance>: its machine's
        n = vmenvs.parse(ref, layout)
        if n and not n.node:
            name = n.machine
    name = aliases.resolve(name, "vm")              # a machine's alias: the machine
    conf = machines.load_settings(name)
    if conf is None:
        from ..containers import envs
        envs.need_full_name(name, "a machine", kind="vm")
        ui.die(f"unknown machine '{name}' ({' '.join(names())}; wjtest machine add adds one)")
    if not INSTANCE_RE.match(inst):
        ui.die(f"bad instance name '{inst}' (lowercase letters, digits and -)")
    return Guest(name, {**DEFAULTS, **conf}, layout, instance_name=inst)


def instances(name: str, layout: config.Layout) -> list[str]:
    d = layout.instances / name
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []
