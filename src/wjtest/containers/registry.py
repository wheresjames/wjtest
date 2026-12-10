"""The registry mirror: a pull-through cache of Docker Hub on
this host, so a project whose tests pull images (docker compose servers, say) gets
them from here in every fresh VM instead of from the internet.

    wjtest-registry-dockerhub   registry:2 in proxy mode, on 127.0.0.1:5000 (VMs reach it at
                                10.0.2.2:5000), its data in $WJTEST_HOME/registry/dockerhub/

A VM run with --packages docker gets Docker set up to use it (DOCKER_SETUP, part of the run
layer); Docker falls back to Docker Hub itself whenever the mirror doesn't answer. Started
on the first run that needs it; `wjtest registry status|stop|clean`.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from .. import config, ui, util

NAME = "wjtest-registry-dockerhub"
IMAGE = "registry:2"
PORT = 5000
UPSTREAM = "https://registry-1.docker.io"
GUEST_URL = f"http://10.0.2.2:{PORT}"

# Run as root in a VM's run layer when its packages include docker.
DOCKER_SETUP = f"""
# wjtest: Docker for the run's user, pulling through the host's mirror
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{{"registry-mirrors": ["{GUEST_URL}"], "insecure-registries": ["10.0.2.2:{PORT}"]}}
EOF
systemctl enable docker 2>/dev/null || true
systemctl restart docker 2>/dev/null || service docker restart 2>/dev/null || true
getent group docker >/dev/null || groupadd docker
usermod -aG docker "${{WJTEST_USER:-tester}}"
"""


def data_dir(layout: config.Layout) -> Path:
    return layout.root / "registry" / "dockerhub"


def _state(e: str) -> str:
    r = subprocess.run([e, "inspect", "--format", "{{.State.Status}}", NAME], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def answering(timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/v2/", timeout=timeout) as r:
            return r.status == 200
    except OSError:
        return False


def ensure(layout: config.Layout) -> bool:
    """The mirror running (started or made when it isn't); False when it can't be (no engine,
    the port taken): runs then pull from Docker Hub as they would anyway."""
    e = util.engine()
    if not e:
        ui.warn("no docker or podman here: no registry mirror; VMs pull from Docker Hub")
        return False
    st = _state(e)
    if st == "running" and answering():
        return True
    if st and st != "running":
        subprocess.run([e, "start", NAME], capture_output=True)
    elif not st:
        d = data_dir(layout)
        d.mkdir(parents=True, exist_ok=True)
        ui.log(f"starting the registry mirror ({NAME} on 127.0.0.1:{PORT}, data in {d})")
        r = subprocess.run([e, "run", "-d", "--restart", "unless-stopped", "--name", NAME,
                            "--label", "wjtest.containers.registry=dockerhub", *util.container_user(e),
                            "-p", f"127.0.0.1:{PORT}:5000", "-v", f"{d}:/var/lib/registry",
                            "-e", f"REGISTRY_PROXY_REMOTEURL={UPSTREAM}", IMAGE], capture_output=True, text=True)
        if r.returncode != 0:
            ui.warn(f"could not start the registry mirror: {r.stderr.strip()}; VMs pull from Docker Hub")
            return False
    for _ in range(20):
        if answering():
            return True
        time.sleep(0.5)
    ui.warn(f"the registry mirror doesn't answer on 127.0.0.1:{PORT}; VMs pull from Docker Hub")
    return False


def status(layout: config.Layout) -> dict:
    e = util.engine()
    d = data_dir(layout)
    size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0
    return {"container": NAME, "state": (_state(e) if e else "") or "absent", "answering": answering(1),
            "data": str(d), "bytes": size, "url": f"127.0.0.1:{PORT} (in VMs {GUEST_URL})"}


def stop(layout: config.Layout) -> None:
    e = util.need_engine()
    subprocess.run([e, "rm", "-f", NAME], capture_output=True)


def clean(layout: config.Layout) -> None:
    """The mirror and everything it cached; the next run that needs it starts it again."""
    stop(layout)
    shutil.rmtree(data_dir(layout), ignore_errors=True)


def command(argv: list[str], layout: config.Layout) -> int:
    sub = argv[0] if argv else "status"
    if sub == "status":
        s = status(layout)
        print(f"{s['container']}: {s['state']}{' (answering)' if s['answering'] else ''}, {s['url']}")
        print(f"cache: {s['bytes'] / 1024 ** 2:.0f} MB in {s['data']}")
        return 0
    if sub == "start":
        return 0 if ensure(layout) else 1
    if sub == "stop":
        stop(layout)
        ui.log(f"{NAME} removed (its cache stays: wjtest registry clean removes it)")
        return 0
    if sub == "clean":
        clean(layout)
        ui.log("the registry mirror and its cache are gone; the next run with Docker in a VM starts it again")
        return 0
    ui.die("wjtest registry status|start|stop|clean")
    return 2
