"""How the Update button's runs went, from the app's own log.

Run by the two acceptance checks on updates beside it:
`python app_updates.py <agent-terminal.log>`, which prints `name = value` lines. Stdlib
only. Tested in `tests/test_app_updates_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

WINDOW = dt.timedelta(days=14)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: (.*)")
# The restart helper's words. The first is new with the fix, so an update run by an older
# helper, which the fix could not reach, is not counted.
STARTED = "the app has exited; updating"
DONE = "update done: "
FAILED = "update failed: "
# Which installed packages `uv sync` replaced. Most updates replace none.
REPLACED = "uv sync replaced: "
# The package whose files include `agent-terminal.exe`, the file that was in use.
APP = "agent-terminal"
# What the helper found of the closed app's process, whether or not uv replaced anything.
ENDED = "the closed app has ended"
RUNS_ON = "the closed app is still running"
# Some process running from the app's exe, in an update that had nothing to replace.
HELD = " is still in use though the app has closed"
# How Windows refuses to replace a file some process still has open: os errors 32 and 5.
IN_USE = ("being used by another process", "(os error 32)", "Access is denied", "(os error 5)")
# Nothing was updated and no window came back: the closed app was still running. Logged
# before STARTED, and only by a helper that waits, so by none older than the fix.
STAYED = "the app did not exit in "
# The pull and uv's sync are each cut off long before this.
UNENDED = dt.timedelta(hours=1)


@dataclass
class Tally:
    """The updates counted so far, and the one being read."""

    worked: int = 0
    # Of those that worked, the ones that replaced `agent-terminal.exe`.
    replaced_app: int = 0
    failed: int = 0
    # Those that met a file in use, or would have had they replaced it.
    blocked: int = 0
    # Those whose helper said what became of the closed app, and those where it ran on.
    looked: int = 0
    ran_on: int = 0
    started: dt.datetime | None = None
    replacing_app: bool = False
    # Whether this update is among the blocked, which it is once however many lines say so.
    counted_blocked: bool = False
    # Reading what uv said of a failure, which runs over several lines.
    failing: bool = False

    def read(self, message: str, at: dt.datetime) -> None:
        """One logged message."""
        self.failing = False
        if message == STARTED:
            self.failed += self.started is not None
            self.started, self.replacing_app, self.counted_blocked = at, False, False
        elif message.startswith(STAYED):
            self.failed += 1
        elif self.started is None:
            return
        elif message.startswith(REPLACED):
            self.replacing_app = APP in message.removeprefix(REPLACED).split(", ")
        elif message in (ENDED, RUNS_ON):
            self.looked += 1
            if message == RUNS_ON:
                self.ran_on += 1
                self.block()
        elif message.endswith(HELD):
            self.block()
        elif message.startswith(DONE):
            self.worked += 1
            self.replaced_app += self.replacing_app
            self.started = None
        elif message.startswith(FAILED):
            self.failed += 1
            self.failing = True
            self.started = None

    def read_refusal(self, words: str) -> None:
        """A line of what a failed update said."""
        if self.failing and any(refusal in words for refusal in IN_USE):
            self.block()
            self.failing = False

    def block(self) -> None:
        """The update being read met a file in use."""
        self.blocked += not self.counted_blocked
        self.counted_blocked = True


def updates(lines: Iterable[str], since: dt.datetime, now: dt.datetime) -> Tally:
    """The updates begun since `since`. One failed whatever stopped it: a refusal, an app
    that never exited, or a helper that died with no word."""
    tally = Tally()
    for line in lines:
        match = LINE.match(line)
        if match is None:
            tally.read_refusal(line)
            continue
        at = dt.datetime.fromisoformat(match[1])
        if at >= since:
            tally.read(match[2], at)
            tally.read_refusal(match[2])
    if tally.started is not None and now - tally.started > UNENDED:
        tally.failed += 1
    return tally


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    tally = updates(lines, now - WINDOW, now)
    return [
        f"updates = {tally.worked + tally.failed}",
        f"updates_that_worked = {tally.worked}",
        f"updates_that_replaced_the_app_exe = {tally.replaced_app}",
        f"updates_that_failed = {tally.failed}",
        f"updates_blocked_by_a_file_in_use = {tally.blocked}",
        f"updates_that_looked_for_the_closed_app = {tally.looked}",
        f"updates_where_the_closed_app_ran_on = {tally.ran_on}",
    ]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
