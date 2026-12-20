"""Another version of one of wjtest's tools: its download and checksum, from
where its publisher lists them (GitHub releases and their digests, nodejs.org, go.dev), or only the
version where the installer checks what it fetches itself (Qt's aqtinstall, Rust's rustup).

What a spec resolved to is kept (state/toolversions.json), so a layer's name doesn't move when a
newer version appears: `wjtest vm tools --force` (and Get newer packages) looks again."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

from .. import config, versions

# Releases on GitHub: (repository, what its tags put before the version).
GITHUB = {"cmake": ("Kitware/CMake", "v"), "ninja": ("ninja-build/ninja", "v"), "uv": ("astral-sh/uv", ""),
          "powershell": ("PowerShell/PowerShell", "v"), "homebrew": ("Homebrew/brew", ""),
          "poco": ("pocoproject/poco", "poco-", "-release")}
# Their installers check what they fetch: the version is all there is to change.
VERSION_ONLY = ("qt6", "rust")


def _cache_file():
    return config.Layout().state / "toolversions.json"


def _cache() -> dict:
    try:
        return json.loads(_cache_file().read_text())
    except (OSError, ValueError):
        return {}


def forget(tids: list[str] | None = None) -> None:
    """Looked up again next time (all, or these tools')."""
    c = _cache()
    keep = {k: v for k, v in c.items() if tids is not None and k.split("|")[0] not in tids}
    f = _cache_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(keep, indent=1))


def _get(url: str, *, raw: bool = False, github: bool = False):
    h = {"User-Agent": "wjtest"}
    if github:
        h["Accept"] = "application/vnd.github+json"
        import os
        if os.environ.get("GITHUB_TOKEN"):
            h["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
        data = r.read()
    return data.decode(errors="replace") if raw else json.loads(data)


def resolve(tid: str, family: str, arch: str, spec: str, t: dict) -> dict:
    """The tool's table for another version: version, url, sha256 for this arch (and path, env and
    check with the version in them changed). ValueError when it can't be had."""
    key = f"{tid}|{family}|{arch}|{spec}"
    c = _cache()
    if key not in c:
        try:
            c[key] = _find(tid, family, arch, spec, t)
        except (OSError, ValueError, KeyError) as e:
            raise ValueError(f"{tid}={spec}: {e}") from None
        f = _cache_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(c, indent=1))
    got = c[key]
    old, new = str(t.get("version", "")), got["version"]
    swap = lambda s: s.replace(old, new) if old and isinstance(s, str) else s      # noqa: E731
    out = {**t, "version": new}
    if got.get("url"):
        out["url"] = got["url"]
    if got.get("sha256"):
        out["sha256"] = {arch: got["sha256"]}
    out["path"] = [swap(p) for p in t.get("path", [])]
    out["env"] = {k: swap(v) for k, v in (t.get("env") or {}).items()}
    if "check" in t:
        out["check"] = swap(t["check"])
    return out


def _find(tid: str, family: str, arch: str, spec: str, t: dict) -> dict:
    from .. import toolsets
    names = t.get("arch_names") or {}
    if toolsets.offered(tid):
        # A toolset that says which versions it can have: its script fetches and checks each.
        have = [x["version"] for x in toolsets.offered(tid)]
        return {"version": _need(spec, have, f"{tid} version")}
    if tid in VERSION_ONLY:
        return {"version": _version_only(tid, family, spec)}
    if tid == "node":
        return _node(t, arch, names, spec)
    if tid == "go":
        return _go(t, arch, names, spec)
    repo, prefix, *suffix = GITHUB.get(tid) or ((t["github"], t.get("tag_prefix", "")) if t.get("github") else (None, ""))
    if repo:
        return _github(repo, prefix, t, arch, names, spec, *suffix)
    raise ValueError(f"wjtest has {t.get('version')} only: it can't look up another version of {tid} yet")


def vcpkg_version(name: str, spec: str) -> str:
    """A vcpkg library's version for a spec (exact, or the newest a wildcard fits), in vcpkg's own
    spelling (1.17.0#2 with its revision), from vcpkg's list of every version it has had."""
    key = f"vcpkg|{name}|{spec}"
    c = _cache()
    if key not in c:
        try:
            got = _get(f"https://raw.githubusercontent.com/microsoft/vcpkg/master/versions/{name[0]}-/{name}.json")
        except OSError as e:
            raise ValueError(f"vcpkg {name}: {e}") from None
        have = []
        for v in got.get("versions", []):
            base = next((v[k] for k in ("version", "version-semver", "version-date", "version-string") if k in v), "")
            have += [f"{base}#{v.get('port-version', 0)}", base]
        c[key] = _need(spec, have, f"vcpkg {name}")
        f = _cache_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(c, indent=1))
    return c[key]


def _need(spec: str, have: list[str], what: str) -> str:
    v = versions.pick(spec, have)
    if not v:
        newest = sorted(have, key=versions._key)[-5:]
        raise ValueError(f"no {what} {spec} (the newest: {', '.join(newest) or 'none found'})")
    return v


def _version_only(tid: str, family: str, spec: str) -> str:
    if tid == "qt6":
        host = {"windows": "windows_x86", "macos": "mac_x64"}.get(family, "linux_x64")
        page = _get(f"https://download.qt.io/online/qtsdkrepository/{host}/desktop/", raw=True)
        have = [f"6.{d[1:-1]}.{d[-1]}" for d in set(re.findall(r'href="qt6_(\d{3,4})/"', page))]
        return _need(spec, have, "Qt")
    # Rust: rustup fetches and checks the toolchain; a release is there when its channel file is.
    cands = [spec] if not versions.is_wild(spec) else [spec[:-1] + str(n) for n in range(0, 15)]
    have = []
    for v in cands:
        try:
            urllib.request.urlopen(urllib.request.Request(f"https://static.rust-lang.org/dist/channel-rust-{v}.toml",
                                                          method="HEAD", headers={"User-Agent": "wjtest"}), timeout=30)
            have.append(v)
        except OSError:
            pass
    return _need(spec, have, "Rust")


def _asset(url_tpl: str, v: str, arch: str, names: dict) -> str:
    return url_tpl.format(version=v, arch=names.get(arch, arch))


def _node(t: dict, arch: str, names: dict, spec: str) -> dict:
    have = [x["version"].removeprefix("v") for x in _get("https://nodejs.org/dist/index.json")]
    v = _need(spec, have, "Node.js")
    url = _asset(t["url"], v, arch, names)
    sums = _get(f"https://nodejs.org/dist/v{v}/SHASUMS256.txt", raw=True)
    name = urllib.parse.unquote(url.rsplit("/", 1)[1])
    sha = next((ln.split()[0] for ln in sums.splitlines() if ln.split()[1:] == [name]), "")
    if not sha:
        raise ValueError(f"nodejs.org lists no checksum for {name}")
    return {"version": v, "url": url, "sha256": sha}


def _go(t: dict, arch: str, names: dict, spec: str) -> dict:
    rels = _get("https://go.dev/dl/?mode=json&include=all")
    have = [r["version"].removeprefix("go") for r in rels if r.get("stable")]
    v = _need(spec, have, "Go")
    url = _asset(t["url"], v, arch, names)
    name = url.rsplit("/", 1)[1]
    files = {f["filename"]: f["sha256"] for r in rels if r["version"] == f"go{v}" for f in r["files"]}
    if name not in files:
        raise ValueError(f"go.dev has no {name}")
    return {"version": v, "url": url, "sha256": files[name]}


def _github(repo: str, prefix: str, t: dict, arch: str, names: dict, spec: str, suffix: str = "") -> dict:
    rels = []
    for page in (1, 2, 3):
        got = _get(f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}", github=True)
        rels += [r for r in got if not r.get("prerelease") and not r.get("draft")]
        if len(got) < 100:
            break
    by_v = {r["tag_name"].removeprefix(prefix).removesuffix(suffix): r for r in rels
            if r["tag_name"].startswith(prefix) and r["tag_name"].endswith(suffix)}
    v = _need(spec, list(by_v), repo.split("/")[1])
    rel = by_v[v]
    url = _asset(t["url"], v, arch, names)
    name = urllib.parse.unquote(url.rsplit("/", 1)[1])
    assets = {a["name"]: a for a in rel.get("assets", [])}
    if name not in assets:
        raise ValueError(f"{repo} {v} has no {name}")
    sha = (assets[name].get("digest") or "").removeprefix("sha256:")
    if not sha and f"{name}.sha256" in assets:                   # a checksum file of its own (uv's)
        sha = _get(assets[f"{name}.sha256"]["browser_download_url"], raw=True).split()[0]
    if not sha:                                                  # a list of them (CMake's SHA-256.txt)
        for n, a in assets.items():
            if re.search(r"sha-?256", n, re.I) and not n.endswith((".asc", ".sig")):
                for ln in _get(a["browser_download_url"], raw=True).splitlines():
                    if ln.split()[1:] and ln.split()[-1].lstrip("*") == name:
                        sha = ln.split()[0]
                        break
            if sha:
                break
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        raise ValueError(f"{repo} {v}: no checksum for {name}, so wjtest won't use it")
    return {"version": v, "url": url, "sha256": sha}
