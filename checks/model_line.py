"""Whether the app showed the local model's line on this PC, from the app's log.

Run by the acceptance check beside it: `python model_line.py <agent-terminal.log>` prints
`name = value` lines. Stdlib only. Tested in `tests/test_model_line_check.py`.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
LINE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: (.*)")
START = re.compile(r"restoring \d+ tabs from ")
TOLD = "this PC's model: "
# What the page is told when it draws no line at all.
NO_LINE = "none here"


def report(lines: Iterable[str], since: dt.datetime) -> list[str]:
    """Judged by start of the app: the router may come up after it, so a start counts as
    without the line only when the page was never told of a model."""
    starts: list[set[str]] = []
    for line in lines:
        match = LINE.match(line)
        if match is None or dt.datetime.fromisoformat(match[1]) < since:
            continue
        if START.match(match[2]):
            starts.append(set())
        elif starts and match[2].startswith(TOLD):
            starts[-1].add(match[2].removeprefix(TOLD))
    told = [states for states in starts if states]
    return [
        f"starts_told = {len(told)}",
        f"starts_without_the_line = {sum(states == {NO_LINE} for states in told)}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    since = dt.datetime.now() - WINDOW
    if installed := os.environ.get("DEVKIT_ACCEPTANCE_SINCE"):
        at = dt.datetime.fromisoformat(installed)
        since = max(since, at.astimezone().replace(tzinfo=None) if at.tzinfo else at)
    print("\n".join(report(lines, since)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
