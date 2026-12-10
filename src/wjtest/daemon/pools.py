"""The daemon's thread pools.

Quick work (reading a file, a `docker ps`, a setting) goes to the loop's default pool. Long work
(typing into a screen for minutes, waiting for it to settle, hashing a download, building or
staging an update, packing a zip) goes to `long_pool`, so a few of those at once can't take
every thread the API's quick requests need.
"""

from __future__ import annotations

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor

QUICK_THREADS = 48       # the default pool: many short waits on files and commands
LONG_THREADS = 12        # at most this many long tasks at once; more wait their turn

long_pool = ThreadPoolExecutor(max_workers=LONG_THREADS, thread_name_prefix="wjtestd-long")


def install(loop: asyncio.AbstractEventLoop) -> None:
    """The loop's default pool, larger than asyncio's own (min(32, CPUs + 4))."""
    loop.set_default_executor(ThreadPoolExecutor(max_workers=QUICK_THREADS, thread_name_prefix="wjtestd"))


async def long(fn, *args, **kwargs):
    """fn(*args, **kwargs) in the pool for long work."""
    return await asyncio.get_running_loop().run_in_executor(long_pool, functools.partial(fn, *args, **kwargs))
