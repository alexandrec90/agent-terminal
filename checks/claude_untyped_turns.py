"""What Claude tabs showed through turns nobody typed, from the app's own log.

Run by the acceptance check beside it: `python claude_untyped_turns.py <agent-terminal.log>`
prints `name = value` lines. Stdlib only. Tested in `tests/test_claude_untyped_turns_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
LINE = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: "
    r"claude tab \w+ began a turn nobody typed while flagged finished, and shows (\w+)"
)


def shown(lines: Iterable[str], since: dt.datetime) -> list[str]:
    """What the tab showed, for each such turn logged from `since` on."""
    found = []
    for line in lines:
        match = LINE.match(line)
        if match is not None and dt.datetime.fromisoformat(match[1]) >= since:
            found.append(match[2])
    return found


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    seen = shown(lines, now - WINDOW)
    return [f"untyped_turns = {len(seen)}", f"shown_finished = {seen.count('finished')}"]


def main(argv: list[str]) -> int:
    path = Path(argv[0])
    if not path.is_file():
        print("\n".join(report([], dt.datetime.now())))
        return 0
    with path.open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
