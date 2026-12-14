"""The event loop ``distill serve`` runs on.

On Windows, Python 3.11's default (proactor) event loop closes a server's listening socket
when a single accept fails -- for instance with WinError 64 when a client gives up during the
handshake -- and logs "Accept failed on a socket". The process keeps running (so does the
curator, in its own thread) while every new connection is refused until a restart.

The selector event loop logs such a failure and keeps listening, so it is used on Windows.
Its limits do not matter here: distill starts no asyncio subprocesses, and ``select`` handles
up to 512 sockets, far more than one factory's agents and reviewers open. Elsewhere uvicorn's
own choice stands (uvloop when installed).
"""

from __future__ import annotations

import asyncio
import sys

_WINDOWS = sys.platform == "win32"   # a variable, so type checkers keep both branches


def event_loop() -> asyncio.AbstractEventLoop:
    """A new event loop for the server; passed to uvicorn as ``loop=``."""
    if _WINDOWS:
        return asyncio.SelectorEventLoop()
    from uvicorn.loops.auto import auto_loop_factory

    return auto_loop_factory(use_subprocess=False)()


LOOP = f"{__name__}:event_loop"
"""The import string uvicorn takes for a custom loop factory."""
