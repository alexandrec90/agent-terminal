"""Starting tabs without one that waits for its models holding up the rest."""

from __future__ import annotations

import asyncio
from typing import Any, cast

from agent_terminal.starts import TabStarts
from agent_terminal.store import Tab


class Stubs:
    """The runner, the page's terminal size and the PR board, as one. A local tab's start
    waits for `models`."""

    size = (24, 80)

    def __init__(self) -> None:
        self.models = asyncio.Event()
        self.log: list[str] = []
        self.starts = TabStarts(
            asyncio.get_running_loop(), cast(Any, self), cast(Any, self), cast(Any, self)
        )

    async def start(self, tab: Tab, size: tuple[int, int]) -> None:
        assert size == self.size
        if tab.agent == "local":
            await self.models.wait()
        self.log.append(tab.id)

    async def scan(self) -> None:
        self.log.append("scan")


def tab(tab_id: str, agent: str) -> Tab:
    return Tab(id=tab_id, project="p", project_path="p", agent=agent, created_at=1.0)


def test_a_waiting_local_tab_lets_the_next_one_start():
    async def go() -> None:
        stubs = Stubs()
        tabs = [tab("a", "local"), tab("b", "claude")]
        await asyncio.wait_for(stubs.starts.start_each(tabs, 0), 5)
        assert stubs.log == ["b"]
        waiting = list(stubs.starts.pending)
        assert len(waiting) == 1
        stubs.models.set()
        await asyncio.wait_for(asyncio.gather(*waiting), 5)
        # The board looks again, for the worktree a local start may have cut.
        assert stubs.log == ["b", "a", "scan"]

    asyncio.run(go())


def test_stopped_a_waiting_tab_never_starts():
    async def go() -> None:
        stubs = Stubs()
        await stubs.starts.start(tab("a", "local"))
        waiting = list(stubs.starts.pending)
        stubs.starts.stop()
        await asyncio.wait(waiting, timeout=5)
        assert waiting[0].cancelled()
        stubs.models.set()
        await asyncio.sleep(0)
        assert stubs.log == []
        assert not stubs.starts.pending

    asyncio.run(go())
