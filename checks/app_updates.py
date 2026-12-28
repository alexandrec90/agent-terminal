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
from dataclasses import dataclass, field
from pathlib import Path

WINDOW = dt.timedelta(days=14)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \w+ [\w.]+: (.*)")
# The app's own word, as Update is pressed. An app that has it starts a helper that answers.
ASKED = "update asked for; closing"
# How long a closed app may take to end from that press. The app ends itself 2 s after its
# window has gone, and took under 3 s from there in every update to 2026-12-28; the owner's
# complaints were of 6 s and 20 s.
ENDS_WITHIN = dt.timedelta(seconds=5)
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
CANNOT_TELL = "Windows would not say whether the closed app has ended"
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
class ClosedApps:
    """What became of the app each press of Update closed."""

    # Presses whose helper found out, those where the app ran on past `ENDS_WITHIN`, and
    # those that ended with nobody having found out.
    looked: int = 0
    ran_on: int = 0
    unanswered: int = 0
    longest: dt.timedelta = dt.timedelta(0)
    asked: dt.datetime | None = None

    def read(self, message: str, at: dt.datetime) -> None:
        if message == ASKED:
            self.give_up()
            self.asked = at
        elif self.asked is None:
            return
        elif message == ENDED:
            self.answer(at, ran_on=at - self.asked > ENDS_WITHIN)
        elif message == RUNS_ON or message.startswith(STAYED):
            self.answer(at, ran_on=True)
        elif message == CANNOT_TELL or message.startswith((DONE, FAILED)):
            self.give_up()

    def answer(self, at: dt.datetime, ran_on: bool) -> None:
        if self.asked is not None:
            self.longest = max(self.longest, at - self.asked)
        self.looked += 1
        self.ran_on += ran_on
        self.asked = None

    def give_up(self) -> None:
        """The press being read, if any, will get no answer now."""
        self.unanswered += self.asked is not None
        self.asked = None


@dataclass
class Tally:
    """The updates counted so far, and the one being read."""

    worked: int = 0
    # Of those that worked, the ones that replaced `agent-terminal.exe`.
    replaced_app: int = 0
    failed: int = 0
    # Those that met a file in use, or would have had they replaced it.
    blocked: int = 0
    closed: ClosedApps = field(default_factory=ClosedApps)
    started: dt.datetime | None = None
    replacing_app: bool = False
    # Whether this update is among the blocked, which it is once however many lines say so.
    counted_blocked: bool = False
    # Reading what uv said of a failure, which runs over several lines.
    failing: bool = False

    def read(self, message: str, at: dt.datetime) -> None:
        """One logged message."""
        self.failing = False
        self.closed.read(message, at)
        if message == STARTED:
            self.failed += self.started is not None
            self.started, self.replacing_app, self.counted_blocked = at, False, False
        elif message.startswith(STAYED):
            self.failed += 1
        elif self.started is None:
            return
        elif message.startswith(REPLACED):
            self.replacing_app = APP in message.removeprefix(REPLACED).split(", ")
        elif message == RUNS_ON or message.endswith(HELD):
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
    if tally.closed.asked is not None and now - tally.closed.asked > UNENDED:
        tally.closed.give_up()
    return tally


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    tally = updates(lines, now - WINDOW, now)
    return [
        f"updates = {tally.worked + tally.failed}",
        f"updates_that_worked = {tally.worked}",
        f"updates_that_replaced_the_app_exe = {tally.replaced_app}",
        f"updates_that_failed = {tally.failed}",
        f"updates_blocked_by_a_file_in_use = {tally.blocked}",
        f"updates_that_looked_for_the_closed_app = {tally.closed.looked}",
        f"updates_where_the_closed_app_ran_on = {tally.closed.ran_on}",
        f"updates_with_no_word_of_the_closed_app = {tally.closed.unanswered}",
        f"longest_a_closed_app_ran_on_s = {tally.closed.longest.total_seconds():g}",
    ]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
