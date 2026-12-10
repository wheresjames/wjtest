"""Why wjtestd didn't start, in words (for the CLI and the tray). Standard library only."""

from __future__ import annotations

import re
from pathlib import Path


def log_tail(path: Path, offset: int = 0, lines: int = 80) -> str:
    """The end of a log from `offset` on (what one start attempt wrote)."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read().decode(errors="replace")
    except OSError as e:
        return f"(no log: {e})"
    out = data.strip().splitlines()[-lines:]
    return "\n".join(out) if out else "(the daemon wrote nothing to its log)"


def diagnose(text: str, daemon_py: str) -> str:
    """A plain-language cause and fix for the common ways wjtestd fails to start."""
    m = re.search(r"No module named '([\w.]+)'", text)
    if m:
        mod = m.group(1).split(".")[0]
        return (f"The Python that runs wjtestd ({daemon_py}) lacks the module '{mod}'. wjtest's dependencies "
                f"probably changed since it was installed: reinstall it, e.g. `uv tool install --reinstall -e "
                f"<wjtest source>` or `pipx reinstall wjtest`.")
    if "AF_UNIX path too long" in text:
        return ("A Unix socket's path is too long (108 bytes at most on Linux, 104 on macOS), and the short link "
                "wjtest uses then (in XDG_RUNTIME_DIR or /tmp/wjtest-<uid>) couldn't be made. Check that /tmp is "
                "writable, or point WJTEST_HOME at a shorter path.")
    if "already runs" in text:
        return "Another wjtestd already runs for this WJTEST_HOME (the tray may not reach it: check its socket)."
    if "Address already in use" in text or "Errno 98" in text:
        return "A port wjtestd listens on is taken by another program ([node] listen in config.toml, or the UI port)."
    if "Permission denied" in text:
        return "wjtestd may not write somewhere it needs (WJTEST_HOME, its state directory, or a port below 1024)."
    if "TOMLDecodeError" in text or "Invalid" in text and "toml" in text.lower():
        return "A configuration file doesn't parse (~/.config/wjtest/config.toml or a machine definition)."
    return ""
