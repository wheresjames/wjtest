"""Runs on a node's own computer: --on <node>/host and --on <node>/<env>@host.

Here (NodeHost): the source goes to the node as an upload; each command is registered there
(POST /hostwork/<id>/command: the command, its variables and secrets in a body, never a URL) and
run by `wjtest relay-run`, which joins its terminal (GET /hostwork/<id>/exec, run_pty) the way
`wjtest term --on <node> -- cmd` does: its output, Ctrl+C, its exit code. Artifacts and reports
come back as a tar of the files asked for.

On the node (daemon/api/hostwork.py, `wjtest _hostrun`): the source is unpacked into a work
folder of its wjtest's (host-work/<id>/src), and each command runs there as the node's user,
as `--on host` or `--on <env>@host` would run it on that computer: its Physical setting, its
environments (hostenvs.py), its build caches; the licences accepted there, or on the computer
the run is from (sent with each command, unless its [node] licences_from_others is off). Not a sandbox, as on this computer:
the node's user, its files.

    host-work/<id>/
        src/          the source, where the commands run
        out/          WJTEST_OUT: whatever a command puts there comes back as artifacts
        work.json     whose it is (the paired computer's user), when it was made, its run here
                      (this computer's record of the work: its Activity, dashboards)
        cmd-<token>.json   a registered command, until it runs (read and removed by _hostrun)
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from .. import config, ui

STALE_S = 7 * 24 * 3600              # a work folder left behind (its run didn't end): removed then
ID_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")


# ---- on the node ---------------------------------------------------------------------------------

def root(layout: config.Layout) -> Path:
    return layout.root / "host-work"


def folder(layout: config.Layout, wid: str) -> Path:
    """A work folder by its id; ValueError for an id that isn't one."""
    if not wid.startswith("w-") or not set(wid) <= ID_CHARS:
        raise ValueError(f"no work folder {wid}")
    d = root(layout) / wid
    if not (d / "work.json").is_file():
        raise ValueError(f"no work folder {wid}")
    return d


def work(layout: config.Layout, wid: str) -> dict:
    """Its work.json: {user, made, run}."""
    return json.loads((folder(layout, wid) / "work.json").read_text())


def owner(layout: config.Layout, wid: str) -> str:
    return str(work(layout, wid).get("user") or "")


def set_run(layout: config.Layout, wid: str, rid: str) -> None:
    """The run this computer records for the work (daemon/runs.py)."""
    f = folder(layout, wid) / "work.json"
    f.write_text(json.dumps({**json.loads(f.read_text()), "run": rid}))


def _extract(data: Path, dest: Path) -> None:
    """A source tar (Source.tar: under src/) into dest, nothing outside it."""
    with tarfile.open(data) as t:
        members = [m for m in t.getmembers() if m.name == "src" or m.name.startswith("src/")]
        if hasattr(tarfile, "data_filter"):
            t.extractall(dest, members=members, filter="data")
        else:                                            # 3.11 before .4: names checked here
            for m in members:
                p = (dest / m.name).resolve()
                if not str(p).startswith(str(dest.resolve()) + os.sep) or m.issym() and os.path.isabs(m.linkname):
                    raise ValueError(f"{m.name}: outside the source")
            t.extractall(dest, members=members)


def prepare(layout: config.Layout, upload: Path, user: str) -> dict:
    """A work folder for a paired computer's run, from its uploaded source: {id, path}."""
    clean(layout)
    wid = "w-" + secrets.token_hex(5)
    d = root(layout) / wid
    d.mkdir(parents=True)
    (d / "out").mkdir()
    try:
        _extract(upload, d)
    except (OSError, tarfile.TarError, ValueError):
        shutil.rmtree(d, ignore_errors=True)
        raise
    (d / "src").mkdir(exist_ok=True)
    (d / "work.json").write_text(json.dumps({"user": user, "made": time.time()}))
    return {"id": wid, "path": str(d / "src")}


def clean(layout: config.Layout) -> None:
    """Work folders older than STALE_S (a run that never ended: its computer went away)."""
    r = root(layout)
    for d in r.iterdir() if r.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            if time.time() - json.loads((d / "work.json").read_text()).get("made", 0) > STALE_S:
                remove(layout, d.name)


def remove(layout: config.Layout, wid: str) -> None:
    from ..hostenvs import remove_tree
    remove_tree(folder(layout, wid))


def register(layout: config.Layout, wid: str, body: dict) -> str:
    """A command to run in the work folder: its token (GET .../exec?token=). Only its owner can
    read it (it may hold secrets); _hostrun removes it when it reads it."""
    d = folder(layout, wid)
    spec = str(body.get("spec") or "host")
    if spec != "host" and not (spec.endswith("@host") and len(spec) > 5):
        raise ValueError(f"{spec}: host or <env>@host")
    cmd = {"spec": spec, "tools": [str(x) for x in body.get("tools") or []], "command": str(body.get("command") or ""),
           "vars": {str(k): str(v) for k, v in (body.get("vars") or {}).items()},
           "cache_key": str(body.get("cache_key") or ""), "shell": str(body.get("shell") or "sh"), "rid": str(body.get("rid") or "")}
    cmd["secrets"] = [n for n in (str(x) for x in body.get("secrets") or []) if n in cmd["vars"]]
    cmd["licenses"] = {str(k): dict(v) for k, v in (body.get("licenses") or {}).items() if isinstance(v, dict)}
    cmd["toolset_dirs"] = [str(x) for x in body.get("toolset_dirs") or []]     # kept by wjtestd (usertoolsets.receive)
    if not cmd["command"].strip():
        raise ValueError("which command?")
    token = secrets.token_hex(8)
    f = d / f"cmd-{token}.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(cmd, out)
    return token


def secret_values(cmd: dict) -> list[str]:
    """The values of a registered command's secrets: masked in this computer's record of it."""
    return [cmd["vars"][n] for n in cmd.get("secrets") or [] if n in cmd.get("vars", {})]


def command_file(layout: config.Layout, wid: str, token: str) -> Path:
    if not token or not all(c in "0123456789abcdef" for c in token):
        raise ValueError("no such command")
    f = folder(layout, wid) / f"cmd-{token}.json"
    if not f.is_file():
        raise ValueError("no such command (each runs once)")
    return f


def runner(f: Path) -> list[str]:
    """What runs a registered command on the node: this wjtest, `_hostrun <file>`."""
    return [sys.executable, "-m", "wjtest", "_hostrun", str(f)]


def files(layout: config.Layout, wid: str) -> dict:
    """{now: the node's clock, src: [[path, mtime]], out: [[path, mtime]]}."""
    d = folder(layout, wid)

    def walk(base: Path) -> list[list]:
        out = []
        for dirpath, dirs, names in os.walk(base):
            dirs[:] = [x for x in dirs if x not in (".git", ".wjtest")]
            rel = os.path.relpath(dirpath, base)
            rel = "" if rel == "." else rel.replace(os.sep, "/") + "/"
            for n in names:
                with contextlib.suppress(OSError):
                    out.append([rel + n, os.lstat(os.path.join(dirpath, n)).st_mtime])
        return out
    return {"now": time.time(), "src": walk(d / "src"), "out": walk(d / "out")}


def fetch(layout: config.Layout, wid: str, rels: list[str]) -> bytes:
    """A tar of these files (src/<path> or out/<path>), each inside the work folder."""
    d = folder(layout, wid).resolve()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for rel in rels:
            p = (d / rel).resolve()
            if not (rel.startswith(("src/", "out/")) and str(p).startswith(str(d) + os.sep) and p.is_file()):
                continue
            t.add(str(p), arcname=rel, recursive=False)
    return buf.getvalue()


def parse_device(spec: str, layout: config.Layout) -> tuple[str, str] | None:
    """(node, android-35@host[/<serial>]) for an Android device on a node's computer; None else."""
    from ..sharing import nodes
    from ..mobile import android
    node, local = nodes.split(spec, layout)
    p = android.parse(local) if node and local else None
    if p and (p[1] == android.HOST or p[1].startswith(android.HOST + "/")):
        return node, local
    return None


def hostrun(path: str) -> int:
    """wjtest _hostrun <command file>: a registered command, run in its work folder as
    --on host or --on <env>@host runs one on this computer (the environment built first when
    missing; its output is the command's). Replaces this process with the command."""
    f = Path(path)
    cmd = json.loads(f.read_text())
    f.unlink()
    d = f.parent
    from .. import licenses
    licenses.ASKING = False         # the terminal is the other computer's: never asked on it
    licenses.GRANTED = cmd.get("licenses") or {}     # what it accepted (unless [node] licences_from_others is off)
    from .. import usertoolsets
    usertoolsets.load(cmd.get("toolset_dirs") or [])  # the toolsets of its own it brought
    from ..catalog import engines
    engines.refuse_off("physical")
    from .. import hostenvs
    from .targets import Host
    t = Host(cmd["spec"], None)
    t.tools = cmd["tools"]
    os.chdir(d / "src")
    req = t.request()
    layout = config.Layout()
    # The node's own: its wjtest (a try's `android open`), whose work this is (the paired
    # computer's user: a device it starts is theirs) and the licences that computer brought.
    user = ""
    with contextlib.suppress(OSError, ValueError):
        user = str(json.loads((d / "work.json").read_text()).get("user") or "")
    v = {**cmd["vars"], "WJTEST_OUT": str(d / "out"), "WJTEST_PYTHON": sys.executable,
         "WJTEST_HOSTWORK_USER": user, "WJTEST_JOB_LICENCES": json.dumps(cmd.get("licenses") or {})}
    cache = hostenvs.cache_dir(cmd["cache_key"], layout) if cmd["cache_key"] else d / "cache"
    if cmd["cache_key"]:
        v["WJTEST_CACHE"] = str(cache)
    shell = cmd["shell"]
    if req:
        try:
            hostenvs.plan(req)
        except ValueError as e:
            raise ui.Fatal(f"{cmd['spec']}: {e}") from None
        try:
            he = hostenvs.build(req, layout)
        except licenses.Needed as e:
            raise ui.Fatal(f"{e}. Accepted on the computer the run is from, or on this one by its own user "
                           "(Settings › Licences, or wjtest licenses accept); a run from another computer never asks") from None
        print(f"-- environment {he.name} ({' '.join(req['toolsets'])})", file=sys.stderr, flush=True)
        for lic in (he.record() or {}).get("licenses") or {}:
            print(f"-- {licenses.get(lic)['label']}: accepted {he.record()['licenses'][lic]}", file=sys.stderr, flush=True)
        cache.mkdir(parents=True, exist_ok=True)
        env = {**hostenvs.environ(he, layout=layout), **hostenvs.cache_vars(cache), **v}
        argv = hostenvs.command(he, [shell, "-c", cmd["command"]])
    else:
        env = {**os.environ, **v}
        argv = [shutil.which(shell) or shell, "-lc", cmd["command"]]
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], argv, env)
    return 0                                     # not reached


# ---- here ----------------------------------------------------------------------------------------

def parse(spec: str, layout: config.Layout) -> tuple[str, str] | None:
    """(node, host | <env>@host) for <node>/host and <node>/<env>@host; None for anything else."""
    from ..sharing import nodes
    node, local = nodes.split(spec, layout)
    from ..mobile import android
    if node and local and (local == "host" or (local.endswith("@host") and local != "@host" and "/" not in local
                                               and not android.parse(local))):
        return node, local
    return None


class Work:
    """A work folder on a node's computer, used outside a run of this computer's (a project's
    Android devices there: mobile/projectapp.py): its files sent as a tar (src/...), commands
    run in it on this terminal (as `wjtest relay-run` joins them), files fetched back, the
    folder removed. A run's own work goes through NodeHost (run/targets.py)."""

    def __init__(self, node: str, layout: config.Layout):
        from ..client import Client
        self.node, self.layout = node, layout
        self.c = Client(layout).ensure()
        self.wid = self.path = ""

    def _api(self, method: str, tail: str, body=None, timeout: float | None = 120):
        try:
            return self.c.request(method, f"/nodes/{self.node}/hostwork{tail}", body, timeout=timeout)
        except Exception as e:  # noqa: BLE001 - the node's own words (refused, not allowed)
            raise ui.Fatal(f"{self.node}: {e}") from None

    def send(self, data: bytes, name: str) -> None:
        """The work folder made there, with this tar (src/...) unpacked in it."""
        try:
            up = self.c.request("POST", f"/nodes/{self.node}/uploads?name=source.tar", data, timeout=600)
        except Exception as e:  # noqa: BLE001
            raise ui.Fatal(f"sending the files to {self.node}: {e}") from None
        made = self._api("POST", "", {"upload": up["id"], "spec": "host", "name": name}, timeout=600)
        self.wid, self.path = made["id"], made["path"]

    def now(self) -> float:
        """The node's clock: files written there after it are this work's."""
        return float(self._api("GET", f"/{self.wid}")["now"])

    def run(self, command: str, spec: str = "host", licences: dict | None = None, cache_key: str = "") -> int:
        """A shell command in the work folder's src/, as --on <spec> runs one on that computer;
        its output on this terminal. Its exit code."""
        from ..cli.termcmd import host_session
        token = self._api("POST", f"/{self.wid}/command", {
            "spec": spec, "tools": [], "command": command, "vars": {}, "secrets": [],
            "licenses": licences or {}, "cache_key": cache_key, "shell": "sh", "rid": ""})["token"]
        return host_session(self.c, f"/nodes/{self.node}/hostwork/{self.wid}/exec", {"token": token}, self.node,
                            no_exit=ui.ERROR)

    def files(self) -> dict:
        """{src: [[path, mtime]...], out: [...]}."""
        return self._api("GET", f"/{self.wid}/files")

    def fetch_into(self, rels: list[str], dest: Path) -> list[str]:
        """Those files (src/... or out/...) into dest, without their first folder."""
        if not rels:
            return []
        from .targets import _extract
        data = self._api("POST", f"/{self.wid}/fetch", {"files": rels}, timeout=600)
        with tempfile.TemporaryDirectory() as tmp:
            names = _extract(io.BytesIO(data), Path(tmp))
            out = []
            for n in names:
                rel = n.split("/", 1)[1] if "/" in n else n
                d = dest / rel
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(Path(tmp) / n), d)
                out.append(rel)
        return out

    def remove(self) -> None:
        if self.wid:
            with contextlib.suppress(ui.Fatal):
                self._api("DELETE", f"/{self.wid}")
            self.wid = ""
