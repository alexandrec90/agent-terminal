"""How the Update button's runs went, from the app's own log.

Run by the acceptance check beside it: `python app_updates.py <agent-terminal.log>`, which
prints `name = value` lines. Stdlib only. Tested in `tests/test_app_updates_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: (.*)")
# The restart helper's words. The first is new with the fix, so an update run by an older
# helper, which the fix could not reach, is not counted.
STARTED = "the app has exited; updating"
DONE = "update done: "
FAILED = "update failed: "
# How Windows refuses to replace a file some process still has open: os errors 32 and 5.
IN_USE = ("being used by another process", "(os error 32)", "Access is denied", "(os error 5)")


def updates(lines: Iterable[str], since: dt.datetime) -> tuple[int, int]:
    """`(updates that ended, those stopped by a file still in use)`. What uv said runs over
    several lines, the ones after the first with no timestamp of their own."""
    ended = blocked = 0
    started = failing = False
    for line in lines:
        match = LINE.match(line)
        if match is None:
            message = line
        else:
            failing = False
            message = match[2]
            if dt.datetime.fromisoformat(match[1]) < since:
                continue
            if message == STARTED:
                started = True
            elif started and message.startswith((DONE, FAILED)):
                ended += 1
                started = False
                failing = message.startswith(FAILED)
        if failing and any(words in message for words in IN_USE):
            blocked += 1
            failing = False
    return ended, blocked


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    ended, blocked = updates(lines, now - WINDOW)
    return [f"updates = {ended}", f"updates_blocked_by_a_file_in_use = {blocked}"]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
