"""The rounds that keep the store up to date: every few seconds, save the tabs whose turn
ended, leave this PC's index if it changed, and once a minute read the other PCs'. Then
one of the recent sessions that have no tab, until the store has them all.

Runs on the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_terminal import agents, attention, carry, pausing
from agent_terminal.carry import Carrier
from agent_terminal.carry_shelf import Shelf
from agent_terminal.gitinfo import GitError
from agent_terminal.runner import LiveTab
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

TICK_SECONDS = 5.0
# How often the other PCs' tabs are read, and a store that failed is tried again.
POLL_SECONDS = 60.0
# How often a worktree is looked at with nothing said in its session: files the user
# edits by hand. Sooner for the tab on screen.
QUIET_CHECK_SECONDS = 600.0
SWEEP_SECONDS = 3600.0
# How often sessions with no tab are looked for.
PAST_LOOK_SECONDS = 3600.0
# How long the app's close waits to leave the turns it paused for the other PCs.
PAUSE_SECONDS = 20.0

# A transcript's size and date.
Look = tuple[int, int]


def look(claude_home: Path, tabs: list[Tab]) -> dict[str, Look]:
    """Each tab's transcript as it is on disk, by session. Blocking."""
    found = {}
    for tab in tabs:
        path = agents.claude_transcript(claude_home, str(tab.session_id))
        if path is not None:
            stat = path.stat()
            found[str(tab.session_id)] = (stat.st_size, stat.st_mtime_ns)
    return found


@dataclass(frozen=True)
class CarryLinks:
    """What carrying sessions asks of the manager."""

    tabs: Callable[[], list[Tab]]
    live: Callable[[], dict[str, LiveTab]]
    active_id: Callable[[], str | None]
    # Redraws the page's tabs; `saved` also writes the session file.
    redraw: Callable[[], None]
    saved: Callable[[], None]
    emit: Callable[[dict[str, Any]], None]
    # How many times the user has gone to a tab, or asked for one.
    moves: Callable[[], int]
    # Opens a tab, or finds the one that already has its session, and goes to it if told to.
    open: Callable[[Tab, bool], Awaitable[None]]
    # Ends an idle tab's process and starts it again, through `before_start`.
    restart: Callable[[LiveTab], Awaitable[None]]
    # Closes a tab, as its own "x" does.
    close: Callable[[Tab], Awaitable[None]]


class Rounds:
    """Saves the tabs `links.live` gives, over and over until stopped."""

    def __init__(
        self,
        shelf: Shelf,
        carrier: Carrier,
        claude_home: Path,
        links: CarryLinks,
        find_past: Callable[[], list[Tab]],
    ) -> None:
        """`find_past` gives the sessions with no tab that are still to be saved. Blocking."""
        self._find_past = find_past
        self._past: list[Tab] = []
        # When to look for them next: not as the app starts, with every tab starting too.
        self.past_at = time.monotonic() + POLL_SECONDS
        self._shelf = shelf
        self._carrier = carrier
        self._claude_home = claude_home
        self._tabs = links.tabs
        self._live = links.live
        self._active_id = links.active_id
        self._close = links.close
        # Each transcript at the last look, and at its last save with when that was.
        self._looked: dict[str, Look] = {}
        self._saved: dict[str, tuple[Look, float]] = {}
        self._swept_at = time.monotonic()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Begin, if not begun."""
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    def stop(self) -> None:
        """Save nothing more."""
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except (OSError, RuntimeError):
                # One round the machine refused must not be the last. A bug is raised.
                log.exception("carrying sessions failed")
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self) -> None:
        """One round."""
        now, shelf = time.monotonic(), self._shelf
        if shelf.problem:
            if now - shelf.tried_at < POLL_SECONDS:
                return
            await shelf.read()
            if shelf.problem:
                return
        await self._save_due(now)
        live = self._live().values()
        working = [str(one.tab.session_id) for one in live if one.status == attention.WORKING]
        if not await shelf.publish(working):
            return
        if now - shelf.read_at >= POLL_SECONDS:
            await shelf.read()
        await self._close_asked()
        if now - self._swept_at >= SWEEP_SECONDS and not shelf.problem:
            self._swept_at = now
            await shelf.reach(shelf.sweep)
        await self._save_past(now)

    async def _close_asked(self) -> None:
        """Close the tabs the user closed at another PC, but none that is mid-turn or has
        anything the store lacks: that is not the tab they closed."""
        for one in list(self._live().values()):
            session_id = str(one.tab.session_id)
            known = self._shelf.known.get(session_id)
            if known is None or one.status in (attention.WORKING, attention.STARTING):
                continue
            saved = self._saved.get(session_id)
            settled = saved is not None and saved[0] == self._looked.get(session_id)
            if settled and self._shelf.closing.wanted(known.entry.version):
                log.info("closing tab %s: the user closed it at another PC", one.tab.id)
                self._shelf.closing.obeyed(known.entry.version)
                await self._close(one.tab)

    async def _save_past(self, now: float) -> None:
        """Save one session that has no tab, so the open ones never wait on them all."""
        if now >= self.past_at:
            self.past_at = now + PAST_LOOK_SECONDS
            self._past = await asyncio.get_running_loop().run_in_executor(None, self._find_past)
        here = {one.tab.session_id for one in self._live().values()}
        self._past = [tab for tab in self._past if tab.session_id not in here]
        if self._past:
            await self._save(self._past.pop(0))

    async def _save_due(self, now: float) -> None:
        """Save each tab between turns whose transcript moved and then held still, and now
        and then those whose did not, for their worktrees."""
        resting = [
            one.tab
            for one in self._live().values()
            if carry.can_carry(one.tab)
            and one.status not in (attention.WORKING, attention.STARTING)
        ]
        run = asyncio.get_running_loop().run_in_executor
        before = self._looked
        self._looked = await run(None, look, self._claude_home, resting)
        for tab in resting:
            session_id = str(tab.session_id)
            seen = self._looked.get(session_id)
            if seen is None or before.get(session_id) != seen or not self._due(tab, seen, now):
                continue
            if not await self._save(tab):
                return
            self._saved[session_id] = (seen, now)

    def _due(self, tab: Tab, seen: Look, now: float) -> bool:
        last = self._saved.get(str(tab.session_id))
        wait = POLL_SECONDS if tab.id == self._active_id() else QUIET_CHECK_SECONDS
        return last is None or last[0] != seen or now - last[1] >= wait

    async def finish(self, paused: bool) -> None:
        """As the app closes, its agents ended if it `paused` them: leave the other PCs the
        turns that cut off, and this PC's last index. Nothing, if the store was never read:
        there is none, or it cannot be reached."""
        if paused:
            pausing.log_paused(self._tabs())
        if self._shelf.problem or self._shelf.read_at == float("-inf"):
            return
        if paused:
            try:
                await asyncio.wait_for(self.save_paused(), PAUSE_SECONDS)
            except TimeoutError:
                log.warning("closed before every paused turn was left for the other PCs")
        await self._shelf.finish()

    async def save_paused(self) -> None:
        """Save the tabs whose turn the app's close cut off, their agents now ended, for
        whichever PC opens them next to carry on with."""
        for tab in [tab for tab in self._tabs() if tab.mid_turn and carry.can_carry(tab)]:
            if not await self._save(tab, paused=True):
                return
            log.info("left session %s, paused, for the other PCs", tab.session_id)

    async def _save(self, tab: Tab, paused: bool = False) -> bool:
        """Save one tab. False if the store cannot be reached, so the rest would fail too.
        Only one `paused` is to be carried on with: a tab open here is this PC's to go on
        with, even one stopped on a question."""
        tab = replace(tab, mid_turn=paused)
        session_id = str(tab.session_id)
        async with self._shelf.locks[session_id]:
            known = self._shelf.known.get(session_id)
            try:
                reached, kept = await self._shelf.reach(lambda: self._carrier.save(tab, known))
            except (GitError, OSError) as exc:
                log.warning("could not save tab %s's session: %s", tab.id, exc)
                return True
            if kept is not None and kept != known:
                self._shelf.keep(session_id, kept)
            return reached
