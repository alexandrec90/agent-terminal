"""The page's end of the socket, which can go and come back while the app runs.

Chromium fails every open socket when the PC sleeps, this loopback one included, and the
page then connects again. What was bound for it meanwhile is held, so a tab's output has
no hole in it.

`checks/page_link.py` reads the lines logged here: change them together.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

log = logging.getLogger(__name__)

# The page is back within seconds or not at all. Past this, messages are dropped, so a
# page that died for good does not fill memory with its tabs' output.
HOLD_SECONDS = 60.0


class PageSocket(Protocol):
    """The part of aiohttp's `WebSocketResponse` used here."""

    @property
    def closed(self) -> bool: ...
    async def send_str(self, data: str) -> None: ...


class PageLink:
    """The socket of the page connected now, if any. Used on the event loop."""

    def __init__(
        self, hold_seconds: float = HOLD_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._hold_seconds = hold_seconds
        self._clock = clock
        self._socket: PageSocket | None = None
        self._connected = asyncio.Event()
        # When the last page went. None before the first, which starts by asking for all
        # it needs, so nothing is held for it.
        self._lost_at: float | None = None

    def attach(self, socket: PageSocket) -> None:
        """Send to this page from now on."""
        if self._lost_at is not None:
            log.info("page reconnected after %.1f s", self._clock() - self._lost_at)
        self._lost_at = None
        self._socket = socket
        self._connected.set()

    def detach(self, socket: PageSocket) -> None:
        """A page's socket ended. One already replaced changes nothing."""
        if self._socket is not socket:
            return
        self._socket = None
        self._connected.clear()
        self._lost_at = self._clock()
        log.info("page disconnected")

    async def send(self, text: str) -> bool:
        """Send to the page, waiting for one that has just gone to come back. False if the
        message was dropped for want of a page."""
        while True:
            socket = self._socket
            if socket is None:
                if not await self._returned():
                    return False
                continue
            if not socket.closed:
                try:
                    await socket.send_str(text)
                except ConnectionError as exc:
                    log.info("page went away mid-send: %s", exc)
                else:
                    return True
            self.detach(socket)

    async def _returned(self) -> bool:
        if self._lost_at is None:
            return False
        left = self._lost_at + self._hold_seconds - self._clock()
        if left <= 0:
            return False
        try:
            await asyncio.wait_for(self._connected.wait(), left)
        except TimeoutError:
            return False
        return True
