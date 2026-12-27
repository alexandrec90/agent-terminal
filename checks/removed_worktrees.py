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
from pathlib import Path

WINDOW = dt.timedelta(days=14)
NOTHING = "nothing"
LINE = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: "
    r"tab (\w+) lost its worktree .+, went on in .+ with (\w+) to ship, and offers (\w+)$"
)


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    """`removed_worktrees_with_work` counts the tabs that had something to ship after their
    worktree went, and `work_without_a_button` those last seen offering nothing for it. The
    last line stands, as a tab catches up with its session a few seconds late."""
    with_work = set()
    last: dict[str, bool] = {}
    for line in lines:
        match = LINE.match(line.rstrip())
        if match is None or dt.datetime.fromisoformat(match[1]) < now - WINDOW:
            continue
        tab, work, offer = match[2], match[3], match[4]
        if work != NOTHING:
            with_work.add(tab)
        last[tab] = work != NOTHING and offer == NOTHING
    return [
        f"removed_worktrees_with_work = {len(with_work)}",
        f"work_without_a_button = {sum(last.values())}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    print("\n".join(report(lines, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
