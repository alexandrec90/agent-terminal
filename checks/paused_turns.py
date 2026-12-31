"""Whether the turns cut off as the app closed went on once their tabs were opened again.

Run by `paused-turns-carry-on.toml`: `python paused_turns.py <agent-terminal.log>`, which
prints `name = value` lines. Stdlib only. Tested in `tests/test_paused_turns_check.py`.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),")
PAUSED = re.compile(r"session (\S+) of tab (\S+) paused mid-turn")
RESTORED = re.compile(r"restoring tab (\S+) \(")
CARRIES_ON = re.compile(r"session (\S+) is told to carry on with its paused turn")
AT_WORK = re.compile(r"session (\S+) is at work again on its paused turn")
LEFT = re.compile(r"session (\S+) is not carried on as paused here")
CLOSING = "app closing"
# A resumed agent is at work in seconds; many tabs starting at once take longer.
STARTS_WITHIN = dt.timedelta(minutes=2)


def report(lines: Iterable[str], since: dt.datetime | None = None) -> list[str]:
    """The paused turns whose tab was opened again, those that came from another PC, and
    those whose agent was not at work within two minutes. An app closed sooner proves
    nothing of a tab it was still starting."""
    paused: dict[str, str] = {}
    waiting: dict[str, dt.datetime] = {}
    reopened = elsewhere = idle = 0
    at: dt.datetime | None = None
    for line in lines:
        stamp = STAMP.match(line)
        if stamp is None:
            continue
        at = dt.datetime.fromisoformat(stamp[1])
        if since is not None and at < since:
            continue
        if match := PAUSED.search(line):
            paused[match[2]] = match[1]
        elif (match := RESTORED.search(line)) and match[1] in paused:
            waiting[paused.pop(match[1])] = at
            reopened += 1
        elif match := CARRIES_ON.search(line):
            if match[1] not in waiting:
                reopened += 1
                elsewhere += 1
            waiting[match[1]] = at
        elif match := (AT_WORK.search(line) or LEFT.search(line)):
            waiting.pop(match[1], None)
        elif CLOSING in line:
            idle += overdue(waiting, at)
            waiting.clear()
    if at is not None:
        idle += overdue(waiting, at)
    return [
        f"paused_turns_reopened = {reopened}",
        f"of_them_from_another_pc = {elsewhere}",
        f"left_idle = {idle}",
    ]


def overdue(waiting: dict[str, dt.datetime], now: dt.datetime) -> int:
    """How many have waited too long to be at work."""
    return sum(now - since > STARTS_WITHIN for since in waiting.values())


def installed_at() -> dt.datetime | None:
    """When this PC last installed the app cleanly, if the job running this says."""
    text = os.environ.get("DEVKIT_ACCEPTANCE_SINCE")
    at = dt.datetime.fromisoformat(text) if text else None
    return at.astimezone().replace(tzinfo=None) if at and at.tzinfo else at


def main(argv: list[str]) -> int:
    lines = Path(argv[0]).read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(report(lines, installed_at())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
