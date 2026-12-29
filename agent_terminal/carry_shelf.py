"""What this PC knows of its own sessions and of the other PCs', kept in step with the store
(`carry_store.py`): each PC leaves one index of its open tabs there, and reads the rest.

Runs on the event loop; what blocks runs in the executor.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_terminal import carry, carry_past, carry_store
from agent_terminal.carry import AHEAD, DIVERGED, Entry, Known
from agent_terminal.carry_store import Store, StoreError
from agent_terminal.history import PastSession, TreeFacts
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

# What is remembered of a session with no tab, in case it is opened again.
FORGET_SECONDS = 60 * 24 * 3600.0
# How long the app's close waits to leave its last index.
FINISH_SECONDS = 5.0


def load_known(path: Path) -> dict[str, Known]:
    """What this PC last saved or took. An unreadable file is as none: the sessions then
    read as gone on in two places, which costs a second copy and never work."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            session_id: Known(carry.entry_from_dict(item["entry"]), item.get("commit"))
            for session_id, item in data.items()
        }
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.error("could not read %s: %s", path, exc)
        return {}


def save_known(path: Path, known: dict[str, Known]) -> None:
    """Replace the file, whole or not at all."""
    body = {
        session_id: {"entry": one.entry.to_dict(), "commit": one.commit}
        for session_id, one in known.items()
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(body), encoding="utf-8")
    os.replace(temporary, path)


def heads(entries: list[Entry]) -> list[Entry]:
    """The entries of one session that no other of them follows, each version once."""
    found: dict[str, Entry] = {}
    for entry in entries:
        followed = any(carry.relation(entry, other) == AHEAD for other in entries)
        if not followed:
            found.setdefault(entry.version, entry)
    return list(found.values())


class Shelf:
    """The sessions, by what each PC last said of them."""

    def __init__(
        self,
        settings: Settings,
        store: Store,
        machine: str,
        tabs: Callable[[], list[Tab]],
        changed: Callable[[], None],
    ) -> None:
        """`changed` is called whenever there is something new to show."""
        self._settings = settings
        self._store = store
        self.machine = machine
        self._tabs = tabs
        self._changed = changed
        self.known = load_known(settings.carry_file)
        self.others: dict[str, list[Entry]] = {}
        self.working: dict[str, set[str]] = {}
        # A session is saved or taken up by one task at a time.
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Why the store could not be reached the last time, or "".
        self.problem = ""
        self.read_at = float("-inf")
        self.tried_at = float("-inf")
        self._index = ""
        self._leaving = threading.Lock()
        self._unused: set[str] = set()

    async def reach(self, work: Callable[[], Any]) -> tuple[bool, Any]:
        """Run something against the store in the executor, returning whether the store
        could be reached, and the answer."""
        self.tried_at = time.monotonic()
        before = self.problem
        answer = None
        try:
            answer = await asyncio.get_running_loop().run_in_executor(None, work)
            self.problem = ""
        except StoreError as exc:
            self.problem = str(exc)
        if self.problem != before:
            log.info("the PC keeping sessions: %s", self.problem or "reached again")
            self._changed()
        return not self.problem, answer

    def keep(self, session_id: str, known: Known) -> None:
        """Note what this PC now has of a session, on disk too."""
        self.known[session_id] = known
        here = {tab.session_id for tab in self._tabs()} | {session_id}
        oldest = time.time() - FORGET_SECONDS
        for key, one in list(self.known.items()):
            if key not in here and one.entry.saved_at < oldest:
                del self.known[key]
        save_known(self._settings.carry_file, self.known)
        self._changed()

    def entries_of(self, session_id: str) -> list[Entry]:
        """What the other PCs have of a session."""
        return [e for found in self.others.values() for e in found if e.session_id == session_id]

    def elsewhere(self, session_id: str | None) -> tuple[str, Entry] | None:
        """The other PCs' newest state of a session, if this PC does not have it: `AHEAD`,
        or `DIVERGED`."""
        known = self.known.get(session_id or "")
        if known is None:
            return None
        found: dict[str, Entry] = {}
        for entry in heads(self.entries_of(known.entry.session_id)):
            stands = carry.relation(known.entry, entry)
            # A side the user closed there is done with: it calls for nothing here.
            if stands != DIVERGED or not entry.closed:
                found[stands] = entry
        state = next((state for state in (DIVERGED, AHEAD) if state in found), None)
        return (state, found[state]) if state else None

    def elsewhere_only(self) -> list[Entry]:
        """The newest state of each session with a tab on another PC and none here."""
        here = {tab.session_id for tab in self._tabs()}
        opened = {e.session_id for found in self.others.values() for e in found if not e.closed}
        return [entry for one in sorted(opened - here) for entry in heads(self.entries_of(one))]

    def closed_elsewhere(self) -> list[Entry]:
        """The newest state of each session the other PCs saved and no PC has a tab of."""
        opened = {tab.session_id for tab in self._tabs()}
        saved: dict[str, list[Entry]] = defaultdict(list)
        for found in list(self.others.values()):
            for entry in found:
                saved[entry.session_id].append(entry)
                if not entry.closed:
                    opened.add(entry.session_id)
        return [e for one, found in saved.items() if one not in opened for e in heads(found)]

    def past(self, folder: Path) -> list[tuple[PastSession, TreeFacts]]:
        """The other PCs' closed sessions of a folder, for its group's dialog. Blocking."""
        return carry_past.offered(self.closed_elsewhere(), folder)

    def own_entries(self) -> list[Entry]:
        """What this PC's index says: its open tabs, and the sessions with none that it
        remembers, for the others to resume, but not one that went on elsewhere since."""
        here = {tab.session_id for tab in self._tabs()}
        found = []
        for session_id, known in self.known.items():
            others = self.entries_of(session_id)
            if session_id in here:
                found.append(replace(known.entry, closed=False))
            elif not any(carry.relation(known.entry, e) == AHEAD for e in others):
                found.append(replace(known.entry, closed=True))
        return found

    async def publish(self, working: Iterable[str]) -> bool:
        """Leave this PC's index, if it says anything new. `working` names the sessions
        mid-turn here. False if the store cannot be reached."""
        text = carry.index_text(self.machine, self.own_entries(), set(working) & set(self.known))
        if text == self._index:
            return not self.problem

        def leave() -> None:
            # In turn: the index left as the app closes may meet one still on its way.
            with self._leaving:
                file = self._settings.data_dir / "carry-index.json"
                file.write_text(text, encoding="utf-8")
                self._store.put({f"{carry_store.MACHINES}/{self.machine}.json": file})

        reached, _ = await self.reach(leave)
        if reached:
            self._index = text
        return reached

    async def finish(self) -> None:
        """As the app closes, tell the other PCs of a tab closed in its last seconds: they
        would list it as open until this app next runs."""
        if self.problem or self.read_at == float("-inf"):
            return
        try:
            await asyncio.wait_for(self.publish(()), FINISH_SECONDS)
        except TimeoutError:
            log.warning("closed before the other PCs could be told of the last tabs")

    async def read(self) -> None:
        """Read what the other PCs have open."""
        reached, found = await self.reach(self._store.indexes)
        if not reached:
            return
        self.read_at = time.monotonic()
        others: dict[str, list[Entry]] = {}
        working: dict[str, set[str]] = {}
        for machine, body in found.items():
            if machine == self.machine:
                continue
            try:
                others[machine], working[machine] = carry.parse_index(body)
            except ValueError as exc:
                log.warning("could not read %s's tabs: %s", machine, exc)
                others[machine] = self.others.get(machine, [])
        if (others, working) != (self.others, self.working):
            self.others, self.working = others, working
            self._changed()

    def sweep(self) -> None:
        """Remove this PC's stored files that no PC's index names. Only those unnamed at
        the last sweep too: a PC may be fetching from an index it read before. Blocking."""
        named = {blob for one in list(self.known.values()) for blob in one.entry.blobs()}
        for body in self._store.indexes().values():
            try:
                entries, _ = carry.parse_index(body)
            except ValueError:
                return  # what it names is unknown, so nothing may go
            named |= {blob for entry in entries for blob in entry.blobs()}
        unused = {blob for blob in self._store.blobs(self.machine) if blob not in named}
        self._store.delete(sorted(unused & self._unused))
        self._unused = unused - self._unused
