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


# Nothing was updated and no window came back: the closed app was still running. Logged
# before STARTED, and only by a helper that waits, so by none older than the fix.
STAYED = "the app did not exit in "
# The pull and uv's sync are each cut off long before this.
UNENDED = dt.timedelta(hours=1)


def updates(lines: Iterable[str], since: dt.datetime, now: dt.datetime) -> tuple[int, int, int]:
    """`(updates that worked, those that did not, those stopped by a file still in use)`.
    One did not work whatever stopped it: a refusal, an app that never exited, or a helper
    that died with no word. What uv said runs over several lines, the ones after the first
    with no timestamp of their own."""
    done = failed = blocked = 0
    started: dt.datetime | None = None
    failing = False
    for line in lines:
        match = LINE.match(line)
        if match is None:
            message = line
        else:
            failing = False
            message = match[2]
            at = dt.datetime.fromisoformat(match[1])
            if at < since:
                continue
            if message == STARTED:
                failed += started is not None
                started = at
            elif message.startswith(STAYED):
                failed += 1
            elif started is not None and message.startswith((DONE, FAILED)):
                failing = message.startswith(FAILED)
                failed += failing
                done += not failing
                started = None
        if failing and any(words in message for words in IN_USE):
            blocked += 1
            failing = False
    if started is not None and now - started > UNENDED:
        failed += 1
    return done, failed, blocked


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    done, failed, blocked = updates(lines, now - WINDOW, now)
    return [
        f"updates = {done + failed}",
        f"updates_that_worked = {done}",
        f"updates_that_failed = {failed}",
        f"updates_blocked_by_a_file_in_use = {blocked}",
    ]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
