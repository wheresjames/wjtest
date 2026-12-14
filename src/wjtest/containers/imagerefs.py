"""Container image references and registries: full references,
digests, what a failed pull means, which registries this engine is logged in to, and a
repository's tags.

wjtest never stores a registry credential: pulls use the engine's own logins (`docker login`,
credential helpers for ECR, Google and Azure). It reads only which registries those are (the
keys of `auths` and `credHelpers`), never a secret.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

DOCKER_HUB = "docker.io"
_HUB_ALIASES = {"docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"}


@dataclass
class Ref:
    registry: str
    repo: str            # library/ubuntu, acme/build-env
    tag: str = ""
    digest: str = ""

    @property
    def name(self) -> str:
        """registry/repo: what a digest is recorded against (RepoDigests)."""
        return f"{self.registry}/{self.repo}"

    def __str__(self) -> str:
        return self.name + (f":{self.tag}" if self.tag else "") + (f"@{self.digest}" if self.digest else "")


def parse(ref: str) -> Ref:
    """A reference as Docker reads it. `ubuntu:24.04` is docker.io/library/ubuntu:24.04; the
    first part is a registry only when it has a dot or a port, or is localhost."""
    ref = ref.strip()
    digest = ""
    if "@" in ref:
        ref, digest = ref.split("@", 1)
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, path = first, rest
    else:
        registry, path = DOCKER_HUB, ref
    if registry in _HUB_ALIASES:
        registry = DOCKER_HUB
    tag = ""
    if ":" in path.rsplit("/", 1)[-1]:
        path, tag = path.rsplit(":", 1)
    if registry == DOCKER_HUB and "/" not in path:
        path = f"library/{path}"
    if not tag and not digest:
        tag = "latest"
    return Ref(registry, path, tag, digest)


def full(ref: str) -> str:
    """The full form wjtest stores: docker.io/library/ubuntu:24.04 for ubuntu:24.04, so
    Podman (which asks about short names) and Docker read it the same."""
    return str(parse(ref))


# ---- what a failed pull means -------------------------------------------------------------------

def login_line(registry: str) -> str:
    """How to log in to a registry, for the user's own terminal."""
    if re.fullmatch(r"\d+\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com", registry):
        region = registry.split(".")[3]
        return f"aws ecr get-login-password --region {region} | docker login --username AWS --password-stdin {registry}"
    if registry.endswith(("-docker.pkg.dev", "gcr.io")):
        return f"gcloud auth configure-docker {registry}"
    if registry.endswith(".azurecr.io"):
        return f"az acr login --name {registry.split('.')[0]}"
    if registry == "ghcr.io":
        return "docker login ghcr.io (a GitHub token with read:packages as the password)"
    return f"docker login {'' if registry == DOCKER_HUB else registry}".rstrip()


def explain(text: str, ref: str) -> str | None:
    """What an engine's pull error means and what to do, or None when it's something else."""
    r = parse(ref)
    t = text.lower()
    if "toomanyrequests" in t or "pull rate limit" in t:
        return "Docker Hub's pull limit for anonymous pulls: log in (docker login), or wait"
    if any(k in t for k in ("unauthorized", "denied", "no basic auth credentials", "authentication required",
                            "requested access to the resource is denied")):
        hub = r.registry == DOCKER_HUB
        why = ("no such image, or it's private" if hub else f"{r.registry} needs a login")
        return f"{why}: {login_line(r.registry)}"
    if any(k in t for k in ("manifest unknown", "not found", "no such image", "name unknown")):
        return f"no such image or tag: {r}"
    if any(k in t for k in ("no such host", "dial tcp", "timeout", "connection refused", "tls handshake")):
        return f"{r.registry} can't be reached from here (network, proxy or the registry's name)"
    return None


def pull(e: str, ref: str, timeout: int = 900) -> str | None:
    """Pulls ref; None when it worked, else what went wrong, explained where wjtest can."""
    p = subprocess.run([e, "pull", "-q", ref], capture_output=True, text=True, timeout=timeout)
    if p.returncode == 0:
        return None
    text = (p.stderr or p.stdout).strip()
    return explain(text, ref) or f"{e} pull {ref}: {text[-300:]}"


def digest_of(e: str, ref: str) -> str:
    """The digest the engine has for ref's repository (after a pull): sha256:…, or ""."""
    want = parse(ref).name
    out = subprocess.run([e, "image", "inspect", "--format", "{{json .RepoDigests}}", ref],
                         capture_output=True, text=True).stdout.strip()
    try:
        found = json.loads(out or "[]") or []
    except ValueError:
        return ""
    for d in found:
        name, _, dig = d.partition("@")
        if parse(name).name == want:
            return dig
    return found[0].partition("@")[2] if found else ""


def resolve(e: str, ref: str) -> tuple[str, str | None]:
    """The tag's digest now (pulling it): (digest, None), or ("", what went wrong)."""
    r = parse(ref)
    tagged = f"{r.name}:{r.tag or 'latest'}"
    err = pull(e, tagged)
    if err:
        return "", err
    dig = digest_of(e, tagged)
    return (dig, None) if dig else ("", f"{tagged} has no digest (a local image, never pushed)")


# ---- the engine's logins: which registries, never a secret -------------------------------------

def _config_files() -> list[Path]:
    home = Path.home()
    out = [Path(os.environ.get("DOCKER_CONFIG", home / ".docker")) / "config.json"]
    run = os.environ.get("XDG_RUNTIME_DIR")
    if run:
        out.append(Path(run) / "containers" / "auth.json")          # Podman
    out.append(home / ".config" / "containers" / "auth.json")
    return out


def logins() -> list[dict]:
    """[{registry, how: "login" | "helper <name>" | "default helper <name>", file}] from the
    engine's config files: only their keys. The secrets in them are never read into memory
    beyond the JSON parse, and never returned."""
    out: dict[str, dict] = {}
    for f in _config_files():
        try:
            cfg = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for reg in (cfg.get("auths") or {}):
            name = parse(reg.removeprefix("https://").split("/v1/")[0].rstrip("/") + "/x").registry
            out.setdefault(name, {"registry": name, "how": "login", "file": str(f)})
        for reg, helper in (cfg.get("credHelpers") or {}).items():
            name = parse(reg + "/x").registry
            out[name] = {"registry": name, "how": f"helper {helper}", "file": str(f)}
        if cfg.get("credsStore"):
            out.setdefault("*", {"registry": "*", "how": f"default helper {cfg['credsStore']}", "file": str(f)})
    return sorted(out.values(), key=lambda x: (x["registry"] == "*", x["registry"]))


# ---- a repository's tags ---------------------------------------------------------------------

class TagsError(Exception):
    pass


def tags(repo: str, limit: int = 100) -> list[str]:
    """A repository's tags, newest first where the registry says: Docker Hub's API for Hub
    images, else `skopeo list-tags` when it's installed. Nothing is asked before a repository
    is entered (no search while typing)."""
    r = parse(repo)
    if r.registry == DOCKER_HUB:
        url = (f"https://hub.docker.com/v2/repositories/{urllib.parse.quote(r.repo)}/tags"
               f"?page_size={min(limit, 100)}&ordering=last_updated")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "wjtest"}), timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise TagsError("no such repository on Docker Hub" if e.code == 404 else f"Docker Hub: {e.code}") from None
        except (OSError, ValueError) as e:
            raise TagsError(f"Docker Hub can't be reached ({e})") from None
        return [x["name"] for x in data.get("results", []) if x.get("name")][:limit]
    if not shutil.which("skopeo"):
        raise TagsError(f"{r.registry} lists tags with skopeo, which isn't installed: type the tag")
    p = subprocess.run(["skopeo", "list-tags", f"docker://{r.name}"], capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise TagsError(explain(p.stderr, str(r)) or p.stderr.strip()[-200:])
    try:
        found = json.loads(p.stdout).get("Tags", [])
    except ValueError:
        found = []
    return list(reversed(found))[:limit]
