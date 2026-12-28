"""What tabs offered for the work they went on with once their worktree was removed, from
the app's own log.

Run by the acceptance check beside it: `python removed_worktrees.py <agent-terminal.log>`
prints `name = value` lines. Stdlib only. Tested in `tests/test_removed_worktrees_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

WINDOW = dt.timedelta(days=14)
# How long a tab may take to offer the button for new work. The owner's took 40 seconds
# when it worked, and had offered nothing after 2 minutes when it did not.
CATCH_UP = dt.timedelta(seconds=60)
NOTHING = "nothing"
KEPT = "kept"
STAMPED = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ ([\w.]+: .*)")
SAID = re.compile(
    r"[\w.]+: tab (\w+) lost its worktree .+, its folder (kept|gone), went on in .+ with"
    r" (\w+) to ship, and offers (\w+)$"
)
APP_CLOSING = "agent_terminal.server: app closing"
# The first a new run says of its tabs. With no closing before it, the last run was killed.
APP_STARTED = re.compile(r"agent_terminal\.manager: restoring \d+ tabs from ")
TAB_CLOSED = re.compile(r"agent_terminal\.manager: closing tab (\w+)")


@dataclass
class Stretch:
    """A tab's work standing without its button: the time so far, the app being open."""

    kept: bool
    # None while the app is closed.
    since: dt.datetime | None
    stood: dt.timedelta = field(default_factory=dt.timedelta)
    until: dt.datetime = dt.datetime.min

    def pause(self, at: dt.datetime) -> None:
        if self.since is not None:
            self.stood += at - self.since
            self.since, self.until = None, at


@dataclass
class Tabs:
    """What the log has said of each such tab so far."""

    since: dt.datetime
    # The tabs that had time to offer their button: they did, or ran past CATCH_UP.
    judged: set[str] = field(default_factory=set)
    missed: set[str] = field(default_factory=set)
    standing: dict[str, Stretch] = field(default_factory=dict)

    def end(self, tab: str, at: dt.datetime) -> None:
        """`tab`'s work got its button, was shipped, or went with its tab."""
        stretch = self.standing.pop(tab, None)
        if stretch is None:
            return
        stretch.pause(at)
        if stretch.stood > CATCH_UP and stretch.until >= self.since:
            self.missed.add(tab)
            if stretch.kept:
                self.judged.add(tab)

    def read(self, tab: str, folder: str, work: str, offer: str, at: dt.datetime) -> None:
        """One line on `tab`."""
        kept = folder == KEPT
        if work != NOTHING and offer != work:
            stretch = self.standing.setdefault(tab, Stretch(kept, at))
            stretch.kept = stretch.kept or kept
            if stretch.since is None:
                stretch.since = at
            return
        self.end(tab, at)
        if work != NOTHING and kept and at >= self.since:
            self.judged.add(tab)

    def pause(self, at: dt.datetime) -> None:
        """The app closed: no tab offers anything until it is open again."""
        for stretch in self.standing.values():
            stretch.pause(at)


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    """`work_without_its_button` counts the tabs whose work stood longer than CATCH_UP
    without the button that ships it, folder kept or gone, whatever became of the work
    after: a person who gave up and shipped it by hand is the symptom too.
    `kept_folders_with_work` counts the tabs that show whether it is fixed: Windows kept the
    removed worktree's folder, and the work got its button or stood too long without.
    A line that does not name the folder is from a build that did not say, and is passed
    over."""
    tabs = Tabs(now - WINDOW)
    last = None
    for line in lines:
        stamped = STAMPED.match(line.rstrip())
        if stamped is None:
            continue
        at, message = dt.datetime.fromisoformat(stamped[1]), stamped[2]
        if said := SAID.match(message):
            tabs.read(said[1], said[2], said[3], said[4], at)
        elif closed := TAB_CLOSED.match(message):
            tabs.end(closed[1], at)
        elif message == APP_CLOSING:
            tabs.pause(at)
        elif APP_STARTED.match(message):
            tabs.pause(last or at)
        last = at
    for tab in list(tabs.standing):
        tabs.end(tab, now)
    return [
        f"kept_folders_with_work = {len(tabs.judged)}",
        f"work_without_its_button = {len(tabs.missed)}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    print("\n".join(report(lines, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
