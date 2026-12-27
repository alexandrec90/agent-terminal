"""What the app's own log says of the window's connection and of its new-session dialog.

Run by the acceptance checks beside it: `python page_link.py <agent-terminal.log>`, which
prints `name = value` lines. Stdlib only. Tested in `tests/test_page_link_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
# Closing the window drops the connection too; the app then says it is closing at once.
CLOSE_GAP = dt.timedelta(seconds=60)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: (.*)")
DIALOG = re.compile(r"new session from a group: Start was ready after (\d+) ms")
LISTED = re.compile(
    r"new-session dialog: past sessions listed: (yes|no), after (\d+) ms, Start usable: (yes|no)"
)
LISTED_WITHIN_MS = 10_000


def entries(lines: Iterable[str], since: dt.datetime) -> list[tuple[dt.datetime, str]]:
    """Each log line's time and message, from `since` on."""
    found = []
    for line in lines:
        match = LINE.match(line)
        if match is None:
            continue
        at = dt.datetime.fromisoformat(match[1])
        if at >= since:
            found.append((at, match[2]))
    return found


def drops(log: list[tuple[dt.datetime, str]], now: dt.datetime) -> tuple[int, int]:
    """`(connections lost while the window was open, those that never came back)`. One lost
    within the last minute is not counted yet."""
    lost = dead = 0
    dropped: dt.datetime | None = None
    for at, message in log:
        if message == "page disconnected":
            dropped = at
        elif dropped is not None and message.startswith("page reconnected"):
            lost += 1
            dropped = None
        elif dropped is not None and message == "app closing":
            if at - dropped > CLOSE_GAP:
                lost += 1
                dead += 1
            dropped = None
    if dropped is not None and now - dropped > CLOSE_GAP:
        lost += 1
        dead += 1
    return lost, dead


def dialogs_after_drops(log: list[tuple[dt.datetime, str]]) -> tuple[int, int]:
    """`(lost connections after which the new-session dialog was opened, dialogs stuck after
    one)`: past sessions still loading after `LISTED_WITHIN_MS`, or Start disabled. Until
    the app is closed, as a restart is what got the owner out of it."""
    tried = stuck = 0
    dropped = counted = False
    for _, message in log:
        if message.startswith("page reconnected"):
            dropped, counted = True, False
        elif message == "app closing":
            dropped = False
        elif dropped and (match := LISTED.match(message)):
            tried += not counted
            counted = True
            late = int(match[2]) > LISTED_WITHIN_MS
            stuck += match[1] == "no" or match[3] == "no" or late
    return tried, stuck


def start_waits(log: list[tuple[dt.datetime, str]]) -> list[int]:
    """How long Start took to be usable, for each session started from a group's "+"."""
    return [int(match[1]) for _, message in log if (match := DIALOG.match(message))]


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    log = entries(lines, now - WINDOW)
    lost, dead = drops(log, now)
    tried, stuck = dialogs_after_drops(log)
    waits = start_waits(log)
    return [
        f"page_drops = {lost}",
        f"page_drops_not_recovered = {dead}",
        f"page_drops_then_a_dialog = {tried}",
        f"dialogs_stuck_after_a_drop = {stuck}",
        f"group_sessions_started = {len(waits)}",
        f"slowest_start_ms = {max(waits, default=0)}",
    ]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
