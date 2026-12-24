"""Whether a local tab waiting for its models froze the window it opened in, from the app's log.

Run by the acceptance check beside it: `python local_waits.py <agent-terminal.log>` prints
`name = value` lines. Stdlib only. Tested in `tests/test_local_waits_check.py`.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
# The page asks for the model as it opens and is told within a few seconds.
ANSWER_WITHIN = dt.timedelta(seconds=30)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: (.*)")
RESTORING = re.compile(r"restoring \d+ tabs from ")
WAITING = re.compile(r"local tab \S+: models unavailable: ")
TOLD = "this PC's model: "


def starts(lines: Iterable[str], since: dt.datetime) -> list[list[tuple[dt.datetime, str]]]:
    """The log since `since`, cut into one list of `(time, message)` per start of the app."""
    found: list[list[tuple[dt.datetime, str]]] = []
    for line in lines:
        match = LINE.match(line)
        if match is None:
            continue
        at = dt.datetime.fromisoformat(match[1])
        if at < since:
            continue
        if RESTORING.match(match[2]):
            found.append([])
        if found:
            found[-1].append((at, match[2]))
    return found


def froze(start: list[tuple[dt.datetime, str]], end: dt.datetime) -> bool | None:
    """Whether the page went unanswered in a start that had a local tab waiting. None for
    a start with none waiting, or over too soon to say."""
    opened = start[0][0]
    if not any(WAITING.match(text) and at - opened <= ANSWER_WITHIN for at, text in start):
        return None
    told = next((at for at, text in start if text.startswith(TOLD)), None)
    if told is not None:
        return told - opened > ANSWER_WITHIN
    return True if end - opened > ANSWER_WITHIN else None


def report(lines: Iterable[str], now: dt.datetime, since: dt.datetime | None = None) -> list[str]:
    found = starts(lines, max(now - WINDOW, since or dt.datetime.min))
    judged = []
    for index, start in enumerate(found):
        # The last start may still be open, silent or not.
        end = now if index == len(found) - 1 else start[-1][0]
        verdict = froze(start, end)
        if verdict is not None:
            judged.append(verdict)
    return [
        f"starts_with_a_local_tab_waiting = {len(judged)}",
        f"starts_that_froze = {sum(judged)}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    installed = os.environ.get("DEVKIT_ACCEPTANCE_SINCE")
    since = dt.datetime.fromisoformat(installed) if installed else None
    if since is not None and since.tzinfo is not None:
        since = since.astimezone().replace(tzinfo=None)
    print("\n".join(report(lines, dt.datetime.now(), since)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
