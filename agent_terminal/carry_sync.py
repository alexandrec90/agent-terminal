"""The user's sessions, on whichever of their PCs they sit at: the page's list of the tabs
open on the others, and taking one up when the user asks or goes back to it.

`carry.py` moves a session, `carry_shelf.py` knows where each stands, `carry_rounds.py`
saves this PC's as they go. Runs on the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_terminal import attention, carry, carry_past, carry_store, pausing
from agent_terminal.carry import AHEAD, BEHIND, SAME, Carrier, CarryError, Entry, Known
from agent_terminal.carry_rounds import POLL_SECONDS, CarryLinks, Rounds
from agent_terminal.carry_shelf import Shelf
from agent_terminal.carry_store import Store, StoreError
from agent_terminal.carry_work import Diverged
from agent_terminal.gitinfo import GitError
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

# How long a tab's start waits to hear whether its session went on elsewhere.
ASK_SECONDS = 12.0
# Both read by `checks/other_pcs.py`.
SHOWN_LINE = "other PCs' sessions shown: %d, under their projects: %d"
OPENED_LINE = "opened another PC's session; user had moved on: %d, view taken from them: %d"
FAILURES = (CarryError, Diverged, GitError, StoreError, OSError)

Handler = Callable[[dict[str, Any]], Awaitable[None]]


async def log_shown(message: dict[str, Any]) -> None:
    """What the page's sidebar shows of the other PCs, whenever it changes."""
    log.info(SHOWN_LINE, int(message["sessions"]), int(message["grouped"]))


async def _open_fetched(links: CarryLinks, tab: Tab, asked: int) -> None:
    """Open a tab now that it is here, and go to it only if the user went nowhere else
    since asking, at the move `asked`: fetching it can take long enough to be at work in
    another."""
    moves, viewed = links.moves(), links.active_id()
    moved_on = moves != asked
    await links.open(tab, not moved_on)
    # A move the user made while it started is their own.
    taken = viewed is not None and links.active_id() != viewed and links.moves() == moves
    log.info(OPENED_LINE, moved_on, moved_on and taken)


class CarrySync:
    """One per app. Does nothing while no place is set to keep sessions."""

    def __init__(
        self,
        settings: Settings,
        links: CarryLinks,
        store: Store | None = None,
        machine: str | None = None,
    ) -> None:
        self._links = links
        name = machine or carry_store.this_machine()
        kept_in = store or carry_store.open_store(settings.sync_store, name)
        self.on = kept_in is not None
        # A folder nobody reads or writes stands in while there is none.
        place = kept_in or carry_store.FolderStore(settings.data_dir / "no-store")
        self.shelf = Shelf(settings, place, name, links.tabs, self._changed)
        self.carrier = Carrier(settings, place, name)
        self.rounds = Rounds(
            self.shelf,
            self.carrier,
            settings.claude_home,
            links,
            lambda: carry_past.to_save(settings, list(links.tabs()), dict(self.shelf.known)),
        )
        # Sessions on their way here, by id, each as a line for the page.
        self._opening: dict[str, str] = {}
        # The count of the user's moves as each was asked for.
        self._asked: dict[str, int] = {}

    def stop(self) -> None:
        """Save nothing more."""
        self.rounds.stop()

    # --- the page ---

    def handlers(self) -> dict[str, Handler]:
        """The message types answered here."""
        return {
            "carry": self._on_ask,
            "carry_open": self._on_open,
            "carry_take": self._on_take,
            "carry_copy": self._on_copy,
            "carry_close": self.shelf.on_close,
            "carry_shown": log_shown,
        }

    def tab_fields(self, tab: Tab) -> dict[str, Any]:
        """Where else the tab's session went on, for its row."""
        found = self.shelf.elsewhere(tab.session_id)
        if found is None:
            return {"carry": None}
        return {"carry": {"state": found[0], "machine": carry.short_name(found[1].machine)}}

    def rows(self) -> list[dict[str, Any]]:
        """The sessions open on other PCs and not here, the latest first."""
        found = [self._row(entry) for entry in self.shelf.elsewhere_only()]
        return sorted(found, key=lambda row: row["updated_at"], reverse=True)

    def _row(self, entry: Entry) -> dict[str, Any]:
        tab = entry.tab
        return {
            "session_id": entry.session_id,
            "version": entry.version,
            "machine": carry.short_name(entry.machine),
            "title": tab.get("title") or tab["agent"],
            "project": tab["project"],
            "project_path": tab["project_path"],
            "updated_at": tab.get("updated_at") or tab["created_at"],
            "working": entry.session_id in self.shelf.working.get(entry.machine, set()),
            "paused": carry.is_paused(entry),
            "left_behind": entry.left_behind,
            "here": Path(tab["project_path"]).is_dir(),
            "opening": entry.session_id in self._opening,
        }

    def _changed(self) -> None:
        self._links.redraw()
        self._send()

    def _send(self, error: str = "") -> None:
        rows = self.rows()
        # One with a row says so there; one from the dialog's list has none.
        listed = {row["session_id"] for row in rows}
        opening = [text for one, text in self._opening.items() if one not in listed]
        self._links.emit(
            {
                "type": "carry",
                "on": self.on,
                "problem": self.shelf.problem,
                "error": error,
                "opening": opening,
                "sessions": rows,
            }
        )

    async def _on_ask(self, _message: dict[str, Any]) -> None:
        """The page is up, its saved tabs restored: begin, and say what there is."""
        if self.on:
            self.rounds.start()
        self._send()

    async def _on_open(self, message: dict[str, Any]) -> None:
        """Open a session of another PC's here: as itself, or beside this PC's own if this
        PC went on with it too."""
        session_id, version = str(message["session_id"]), str(message["version"])
        entries = self.shelf.entries_of(session_id)
        entry = next((e for e in entries if e.version == version), None)
        if entry is not None:
            await self._bring(entry, lambda: self._take_or_copy(entry))

    async def _on_take(self, message: dict[str, Any]) -> None:
        """Carry on here with a tab that went on elsewhere. Its start does the taking up."""
        live = self._links.live().get(str(message["id"]))
        if live is not None and live.status != attention.WORKING:
            await self._links.restart(live)

    async def _on_copy(self, message: dict[str, Any]) -> None:
        """Open the other PC's side of a session that went on in two places, as a tab of
        its own."""
        tab = next((t for t in self._links.tabs() if t.id == message["id"]), None)
        found = self.shelf.elsewhere(tab.session_id) if tab else None
        if found is not None:
            await self._bring(found[1], lambda: self._copy_and_settle(found[1]))

    async def _bring(self, entry: Entry, fetch: Callable[[], Awaitable[Tab]]) -> None:
        """Open the tab `fetch` makes of an entry, saying so meanwhile, or why it failed."""
        # Before the return: a second click on it is not going somewhere else.
        self._asked[entry.session_id] = self._links.moves()
        if entry.session_id in self._opening:
            return
        title, name = entry.tab.get("title") or "a session", carry.short_name(entry.machine)
        self._opening[entry.session_id] = f"Opening {title} from {name}…"
        self._send()
        error = ""
        try:
            tab = await fetch()
            await _open_fetched(self._links, tab, self._asked[entry.session_id])
        except FAILURES as exc:
            log.warning("could not open %s from %s: %s", entry.session_id, entry.machine, exc)
            error = f"Could not open {entry.tab.get('title') or 'it'}: {exc}"
        finally:
            del self._opening[entry.session_id], self._asked[entry.session_id]
            self._send(error)

    async def _take_or_copy(self, entry: Entry) -> Tab:
        async with self.shelf.locks[entry.session_id]:
            known = self.shelf.known.get(entry.session_id)
            if known is not None and carry.relation(known.entry, entry) in (SAME, BEHIND):
                entry = known.entry
            try:
                cut = await self._take(entry, known)
            except Diverged as exc:
                log.info("session %s opens as a copy: %s", entry.session_id, exc)
                return await self._copy(entry)
        return replace(carry.tab_for(entry), carried=cut)

    async def _take(self, entry: Entry, known: Known | None) -> bool:
        run = asyncio.get_running_loop().run_in_executor
        taken, cut = await run(None, self.carrier.take, entry, known)
        self.shelf.keep(entry.session_id, taken)
        log.info("took up session %s from %s", entry.session_id, entry.machine)
        return cut

    async def _copy(self, entry: Entry) -> Tab:
        return await asyncio.get_running_loop().run_in_executor(None, self.carrier.copy, entry)

    async def _copy_and_settle(self, entry: Entry) -> Tab:
        """Copy the other PC's side. This PC's then stands for the session on every PC."""
        copied = await self._copy(entry)
        async with self.shelf.locks[entry.session_id]:
            known = self.shelf.known[entry.session_id]
            settled = replace(
                known.entry,
                version=uuid.uuid4().hex,
                ancestry=carry.descended(known.entry, entry),
                machine=self.shelf.machine,
            )
            self.shelf.keep(entry.session_id, Known(settled, known.commit))
        return copied

    # --- a tab's start ---

    async def before_start(self, tab: Tab) -> None:
        """Take up what another PC did with the tab's session since this one had it. Never
        fails: a tab that cannot is started as it is, and says why."""
        shelf, session_id = self.shelf, tab.session_id
        if not self.on or session_id is None or session_id not in shelf.known:
            return
        if time.monotonic() - max(shelf.read_at, shelf.tried_at) > POLL_SECONDS:
            try:
                await asyncio.wait_for(shelf.read(), ASK_SECONDS)
            except TimeoutError:
                log.warning("no word on session %s: the store is slow", session_id)
        async with shelf.locks[session_id]:
            found = shelf.elsewhere(session_id)
            if found is not None or shelf.at_work_elsewhere(session_id):
                pausing.leave_to_other_pc(tab)
            if found is None or found[0] != AHEAD:
                return
            await self._pick_up(tab, found[1], shelf.known[session_id])

    async def _pick_up(self, tab: Tab, entry: Entry, known: Known) -> None:
        name = carry.short_name(entry.machine)
        self._say(tab, f"Picking up what {name} did...")
        try:
            cut = await self._take(entry, known)
        except FAILURES as exc:
            log.warning("could not take up session %s: %s", entry.session_id, exc)
            self._say(tab, f"Could not pick up what {name} did: {exc}")
            return
        tab.cwd = entry.tab["cwd"]
        tab.title = entry.tab.get("title") or tab.title
        tab.updated_at = entry.tab.get("updated_at")
        tab.carried = tab.carried or cut
        # Paused there in its turn: this start carries on with it, unless a third PC does.
        tab.mid_turn = carry.is_paused(entry) and not self.shelf.at_work_elsewhere(entry.session_id)
        self._links.saved()

    def _say(self, tab: Tab, text: str) -> None:
        self._links.emit({"type": "output", "id": tab.id, "data": f"{text}\r\n"})
