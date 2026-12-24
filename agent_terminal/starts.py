"""Starts the tabs' processes for the manager, none of them holding up the page.

The page's messages are handled in turn, and a local tab's start waits for as long as its
models are down: awaited there, it would freeze every other tab and the button that turns
the model on. So a local tab starts in a task of its own.
"""

from __future__ import annotations

import asyncio
import logging

from agent_terminal import agents
from agent_terminal.pr_board import PrBoard
from agent_terminal.runner import TabRunner
from agent_terminal.store import Tab
from agent_terminal.terminal_requests import TerminalRequests

log = logging.getLogger(__name__)


class TabStarts:
    """Runs on the event loop."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        runner: TabRunner,
        terminal: TerminalRequests,
        board: PrBoard,
    ) -> None:
        self._loop = loop
        self._runner = runner
        self._terminal = terminal
        self._board = board
        # Local tabs on their way up, those waiting for their models included.
        self.pending: set[asyncio.Task[None]] = set()

    async def start(self, tab: Tab) -> None:
        """Start a tab's process. Returns at once for a local tab, started or not."""
        if tab.agent != agents.LOCAL:
            await self._runner.start(tab, self._terminal.size)
            return
        task = self._loop.create_task(self._start_local(tab))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def start_each(self, tabs: list[Tab], gap: float) -> None:
        """Start saved tabs in order, `gap` seconds apart."""
        for tab in tabs:
            await self.start(tab)
            await asyncio.sleep(gap)

    async def _start_local(self, tab: Tab) -> None:
        try:
            await self._runner.start(tab, self._terminal.size)
            await self._board.scan()  # a worktree cut in the start is new to the board
        except (OSError, RuntimeError):
            log.exception("local tab %s did not start", tab.id)

    def stop(self) -> None:
        """Give up on the local tabs still on their way: the app is closing."""
        for task in self.pending:
            task.cancel()
