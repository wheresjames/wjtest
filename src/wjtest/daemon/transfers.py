"""Start's uploads, and the downloads folder (what each file is, its hash). Daemon has
Transfers' methods."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import time
from pathlib import Path

from aiohttp import web

from ..catalog import disktree, guests, layers
from .common import Busy, Refused, node_config

# Microsoft's ISO names: 26100.1742.240906-0331.ge_release_..._CLIENT_LTSC_EVAL_x64FRE_en-us.iso,
# Win11_24H2_English_x64.iso, ..._SERVER_EVAL_x64FRE_...
WINDOWS_ISO = re.compile(r"(?i)(_x64fre_|_x86fre_|_arm64fre_|^win(dows)?[_-]?1[01]|_client_|_server_eval)")


class Transfers:
    """Daemon's methods for transfers (self: the Daemon)."""

    # -- Start's uploads (POST /uploads): spooled here until their machines have them --
    def uploads_dir(self) -> Path:
        return self.layout.state / "uploads"

    def upload_file(self, uid: str, user: str) -> Path:
        meta = self.uploads_dir() / uid / "upload.json"
        try:
            m = json.loads(meta.read_text())
        except (OSError, ValueError):
            raise Refused(f"no upload {uid} (uploads are kept 24 hours)") from None
        if m.get("user") != user:
            raise Refused(f"upload {uid} is someone else's")
        return self.uploads_dir() / uid / m["name"]

    def upload_done(self, uid: str) -> None:
        """The upload's spool goes when no start still needs it (queued, starting, copying)."""
        for x in self.leases.current():
            q = x.info.get("start") or {}
            if q.get("upload") != uid:
                continue
            sj = self.jobs.get(x.info["setup_job"]) if x.info.get("setup_job") else None
            if not sj or sj["state"] in ("queued", "running"):
                return
        shutil.rmtree(self.uploads_dir() / uid, ignore_errors=True)

    def uploads_room(self, adding: int) -> None:
        """Refuses (Refused) more uploads than this computer keeps at once: all of them together,
        the ones being sent too, at most [node] start_uploads_total_mb (10240), and 1 GB of the
        disk left free."""
        d = self.uploads_dir()
        limit = int(node_config().get("start_uploads_total_mb", 10240)) * 1024 * 1024
        have = 0
        for f in d.rglob("*") if d.is_dir() else []:
            with contextlib.suppress(OSError):
                have += f.stat().st_size if f.is_file() else 0
        if have + adding > limit:
            raise Refused(f"uploads waiting here add up to more than {limit >> 20} MB ([node] start_uploads_total_mb): "
                          "they go when their starts are done, or after 24 hours")
        if shutil.disk_usage(self.layout.state).free - adding < 1 << 30:
            raise Refused("less than 1 GB of this computer's disk would be left free")

    def uploads_clean(self, max_age: float = 24 * 3600) -> None:
        d = self.uploads_dir()
        for x in d.iterdir() if d.is_dir() else []:
            with contextlib.suppress(OSError):
                if time.time() - x.stat().st_mtime > max_age:
                    shutil.rmtree(x, ignore_errors=True)

    def downloads(self) -> dict:
        """downloads/: what each file is, which image versions were built from it, and which
        machines' next build would use it."""
        d = self.layout.downloads
        built: dict[str, list[dict]] = {}
        wanted: dict[str, list[str]] = {}
        manual: set[str] = set()
        for name in guests.names():
            g = self._guest(name)
            for v in layers.versions(g.images_dir):
                for f in disktree.source_files(g, v, g.image_meta(v), d)["files"]:
                    built.setdefault(f["file"], []).append({"machine": name, "version": v.name,
                                                             "current": g.image() == v.resolve()})
                    if f["kind"] == "installer":
                        manual.add(f["file"])
            for key in ("GUEST_IMAGE_URL", "GUEST_VIRTIO_URL", "GUEST_ISO_URL", "GUEST_IMAGE_FILE"):
                if g[key]:
                    wanted.setdefault(os.path.basename(g[key].split("?", 1)[0]), []).append(name)
            if g.windows:
                # Both ISOs are named by where their URLs redirect, not by the URLs: the drivers'
                # by their name (they come back by themselves), Windows' by Microsoft's naming
                # (its evaluation link sometimes needs a person). Other ISOs aren't Windows'.
                for f in (d.glob("*.iso") if d.is_dir() else []):
                    if f.name.startswith("virtio-win"):
                        wanted.setdefault(f.name, []).append(name)
                    elif WINDOWS_ISO.search(f.name):
                        wanted.setdefault(f.name, []).append(name)
                        manual.add(f.name)
            if g["GUEST_IMAGE_PATTERN"] and d.is_dir():
                for f in d.iterdir():
                    if re.fullmatch(g["GUEST_IMAGE_PATTERN"], f.name):
                        wanted.setdefault(f.name, []).append(name)
        files = []
        for f in sorted(d.iterdir()) if d.is_dir() else []:
            if not f.is_file() or f.name.endswith((".progress", ".progress.tmp")):
                continue
            if (d / f"{f.name}.progress").exists():
                continue                # being downloaded: under "Downloading now" instead
            st = f.stat()
            files.append({"name": f.name, "bytes": st.st_blocks * 512, "size": st.st_size,
                          "modified": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                          "partial": f.name.endswith(".part"), "built": built.get(f.name, []),
                          "wanted": sorted(set(wanted.get(f.name, []))), "manual": f.name in manual})
        return {"dir": str(d), "files": files, "building": self.building(), "active": self.active_downloads()}

    def active_downloads(self) -> list[dict]:
        """Downloads under way (util.curl's <file>.progress, from jobs and from wjtestd itself):
        how far each is. One not updated for 30 s has stopped."""
        out = []
        d = self.layout.downloads
        for p in sorted(d.glob("*.progress")) if d.is_dir() else []:
            with contextlib.suppress(OSError, ValueError):
                x = json.loads(p.read_text())
                if time.time() - float(x.get("updated", 0)) < 30:
                    out.append({k: x.get(k) for k in ("name", "url", "bytes", "total", "speed", "percent", "started")})
        return out

    def download_info(self, name: str) -> dict:
        """One download in detail: where it is (or was), where it came from, what was recorded
        about it when images were built from it (size, SHA-256), what uses it, and what deleting
        it means. A file deleted from downloads/ is still described from those records."""
        if "/" in name or name.startswith("."):
            raise web.HTTPNotFound(text=f"no download {name}")
        listing = self.downloads()
        f = self.layout.downloads / name
        here = next((x for x in listing["files"] if x["name"] == name), None)
        recorded = []
        for g_name in guests.names():
            g = self._guest(g_name)
            for v in layers.versions(g.images_dir):
                for s in disktree.source_files(g, v, g.image_meta(v), self.layout.downloads)["files"]:
                    if s["file"] == name:
                        recorded.append({"machine": g_name, "version": v.name, **{k: s.get(k) for k in
                                         ("url", "kind", "size", "sha256", "downloaded")}})
        if not here and not recorded:
            raise web.HTTPNotFound(text=f"no download {name}")
        known = self._sha_cache().get(name)
        st = f.stat() if f.is_file() else None
        sha = known["sha256"] if known and st and known["size"] == st.st_size and known["mtime"] == st.st_mtime else None
        rec_sha = next((r["sha256"] for r in recorded if r.get("sha256")), None)
        return {"name": name, "path": str(f), "present": bool(st), "dir": listing["dir"],
                "url": next((r["url"] for r in recorded if r.get("url")), ""),
                "kind": next((r["kind"] for r in recorded if r.get("kind")), ""),
                **({k: here[k] for k in ("bytes", "size", "modified", "partial", "built", "wanted", "manual")} if here else
                   {"built": [{"machine": r["machine"], "version": r["version"]} for r in recorded], "wanted": []}),
                "recorded": recorded, "sha256": sha, "recorded_sha256": rec_sha,
                "matches": (sha == rec_sha) if sha and rec_sha else None, "building": listing["building"]}

    def _sha_cache(self) -> dict:
        try:
            return json.loads((self.layout.state / "download-sha256.json").read_text())
        except (OSError, ValueError):
            return {}

    def download_sha256(self, name: str) -> dict:
        """The SHA-256 of a file in downloads/ (read in full: seconds per GB), kept with its
        size and time so it isn't read again while it's the same file."""
        f = self.layout.downloads / name
        if "/" in name or name.startswith(".") or not f.is_file():
            raise web.HTTPNotFound(text=f"no download {name}")
        st = f.stat()
        known = self._sha_cache().get(name)
        if known and known.get("size") == st.st_size and known.get("mtime") == st.st_mtime:
            return self.download_info(name)          # the same file: read once is enough
        # One at a time: each reads a whole file (gigabytes), and anyone enrolled may ask.
        if not self._hashing.acquire(blocking=False):
            raise Busy("another download is being checked: try again when it's done")
        try:
            sha = disktree.sha256_file(f)
        finally:
            self._hashing.release()
        cache = self._sha_cache()
        cache[name] = {"sha256": sha, "size": st.st_size, "mtime": st.st_mtime}
        with contextlib.suppress(OSError):
            (self.layout.state / "download-sha256.json").write_text(json.dumps(cache, indent=1) + "\n")
        return self.download_info(name)
