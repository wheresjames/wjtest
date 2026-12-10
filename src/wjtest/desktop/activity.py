"""A terminal's long commands, shown in the web page and the widget.

What runs as a job, a run, or under a hold or lease is wjtestd's to show already. The rest
(sending an image, saving a container...) says so itself here: a connection, open while the
command runs, that takes nothing and locks nothing. Without a wjtestd nothing happens.
"""

from __future__ import annotations

import contextlib
import os
import threading
from urllib.parse import quote

AFTER_S = 2.0          # quicker ones aren't worth a line
# (command, subcommand; "": any). Their first two words are all that's sent: no arguments.
COMMANDS = {("image", "push"), ("image", "pull"), ("copy", "image"), ("copy", "layer"), ("copy", "vm"), ("copy", "docker"), ("container", "save"), ("blueprint", "verify"), ("blueprint", "import"),
            ("blueprint", "export"), ("blueprint", "save"), ("doctor", "install"), ("node", "install"),
            ("node", "update"), ("node", "uninstall"), ("physical", "setup"), ("clean", ""),
            ("task", ""), ("disk", "")}


def label(argv: list[str]) -> str:
    """What the command is shown as ("": it isn't)."""
    if not argv:
        return ""
    sub = argv[1] if len(argv) > 1 else ""
    if (argv[0], sub) in COMMANDS:
        return f"{argv[0]} {sub}"
    return argv[0] if (argv[0], "") in COMMANDS else ""


@contextlib.contextmanager
def shown(argv: list[str], layout):
    """Shows the command while the block runs, if it takes a while."""
    text = label(argv)
    if not text or os.environ.get("WJTEST_JOB") or {"-h", "--help"} & set(argv):
        yield
        return
    done = threading.Event()
    threading.Thread(target=_tell, args=(text, layout, done), daemon=True).start()
    try:
        yield
    finally:
        done.set()


def _tell(text: str, layout, done: threading.Event) -> None:
    if done.wait(AFTER_S):
        return
    with contextlib.suppress(Exception):       # only for show: never the command's failure
        import asyncio

        import aiohttp

        from ..client import API, Client
        c = Client(layout)
        if not c.alive():
            return

        async def main():
            conn, base, auth = c.aio()
            async with aiohttp.ClientSession(connector=conn, headers={**c.client_headers(), **auth}) as s, \
                    s.ws_connect(f"{base}{API}/activity/hold?label={quote(text)}", heartbeat=20) as ws:
                while not done.is_set():
                    with contextlib.suppress(asyncio.TimeoutError):
                        m = await asyncio.wait_for(ws.receive(), 1)
                        if m.type != aiohttp.WSMsgType.TEXT:
                            return
        asyncio.run(main())
