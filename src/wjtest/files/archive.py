"""A folder as a .zip, streamed: the file browser's "Download folder". The readers (a disk's
guestfish, a container's `docker cp`) give a tar stream; it becomes a zip as it is read, so
nothing the size of the folder is kept in memory or on disk.

    tar_to_zip(proc.stdout, writer, top="apt", strip_first=True)

Each entry goes under `top/`. guestfish's names start with "./"; docker's with the folder's
own name (strip_first drops it). Directories, files and symbolic links are kept (links as
Info-ZIP does: the target as the content, the link mode in the external attributes); a hard
link becomes a symbolic link to the file it shares; devices, sockets and FIFOs are left out.
"""

from __future__ import annotations

import shutil
import stat
import tarfile
import time
import zipfile
from typing import IO

ZIP64_FROM = 2 ** 31 - 1      # a file at least this big needs zip64 sizes, said before its data


def _name(raw: str, strip_first: bool) -> str:
    name = raw.removeprefix("./")
    if name == ".":
        name = ""
    if strip_first:
        name = name.split("/", 1)[1] if "/" in name else ""
    return name.strip("/")


def _info(path: str, m: tarfile.TarInfo, kind: int, mode: int) -> zipfile.ZipInfo:
    t = time.localtime(max(m.mtime, 315532800))           # zip dates start in 1980
    info = zipfile.ZipInfo(path, date_time=t[:6])
    info.external_attr = ((kind | (mode & 0o7777)) << 16) | (0x10 if kind == stat.S_IFDIR else 0)
    info.create_system = 3                                  # Unix: the mode above counts
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def tar_to_zip(src: IO[bytes], out, top: str, strip_first: bool = False) -> dict:
    """Reads a tar stream from src and writes a zip of it to out (anything with write()).
    Returns {files, dirs, links, skipped}."""
    top = top.strip("/") or "root"
    counts = {"files": 0, "dirs": 0, "links": 0, "skipped": 0}
    with tarfile.open(fileobj=src, mode="r|*") as tf, \
            zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        head = tarfile.TarInfo(top)
        head.mtime = int(time.time())                       # the folder itself: dated now
        zf.writestr(_info(top + "/", head, stat.S_IFDIR, 0o755), b"")
        for m in tf:
            rel = _name(m.name, strip_first)
            if not rel:
                continue                                    # the folder itself: written above
            path = f"{top}/{rel}"
            if m.isdir():
                zf.writestr(_info(path + "/", m, stat.S_IFDIR, m.mode), b"")
                counts["dirs"] += 1
            elif m.isreg():
                f = tf.extractfile(m)
                with zf.open(_info(path, m, stat.S_IFREG, m.mode), "w", force_zip64=m.size >= ZIP64_FROM) as w:
                    if f:
                        shutil.copyfileobj(f, w, 1 << 20)
                counts["files"] += 1
            elif m.issym() or m.islnk():
                target = m.linkname
                if m.islnk():
                    # A hard link names its twin from the archive's top: point at it from here.
                    twin = _name(target, strip_first)
                    depth = rel.count("/")
                    target = "../" * depth + twin
                zf.writestr(_info(path, m, stat.S_IFLNK, 0o777), target)
                counts["links"] += 1
            else:
                counts["skipped"] += 1
    return counts
