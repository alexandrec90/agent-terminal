"""Closing a tab that is open on another of the user's PCs, from this one.

Each PC writes only its own index (`carry_shelf.py`), so this one asks there, and the PC
with the tab closes it when it next reads the others', which may be days on if its app is
not running. What is asked for is one saved state of the session: a tab that has gone on
since is not the one the user closed, and stays.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path

from agent_terminal.carry import Entry

log = logging.getLogger(__name__)


def _names(data: object) -> set[str]:
    return {item for item in data if isinstance(item, str)} if isinstance(data, list) else set()


class Closing:
    """The states of sessions asked to be closed: by this PC, and of this PC."""

    def __init__(self, path: Path) -> None:
        self._path = path
        # What this PC asked for, by version, and what it did of the others' asks. Both
        # outlive the app, or a tab opened again would be closed again.
        self.asked: set[str] = set()
        self._done: set[str] = set()
        self._requested: set[str] = set()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.asked, self._done = _names(data["asked"]), _names(data["done"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.error("could not read %s: %s", path, exc)

    def _save(self) -> None:
        temporary = self._path.with_suffix(".tmp")
        body = {"asked": sorted(self.asked), "done": sorted(self._done)}
        temporary.write_text(json.dumps(body), encoding="utf-8")
        os.replace(temporary, self._path)

    def ask(self, entries: Iterable[Entry]) -> None:
        """Have the tabs with these states closed, wherever they are open."""
        self.asked |= {entry.version for entry in entries if not entry.closed}
        self._save()

    def wanted(self, version: str) -> bool:
        """Whether another PC asked for this state's tab here to be closed, and it has not
        been."""
        return version in self._requested - self._done

    def obeyed(self, version: str) -> None:
        """The tab is closed. Opened again as it was, it stays."""
        self._done.add(version)
        self._save()

    def update(self, entries: Iterable[Entry], here: set[str], requested: set[str]) -> None:
        """Take in the other PCs' indexes: their `entries` and what they have `requested`.
        An ask ends once no other PC has that state open, or once a tab `here` does."""
        still_open = {e.version for e in entries if not e.closed and e.session_id not in here}
        before = (self.asked, self._done)
        self._requested = requested
        self.asked, self._done = self.asked & still_open, self._done & requested
        if (self.asked, self._done) != before:
            self._save()
