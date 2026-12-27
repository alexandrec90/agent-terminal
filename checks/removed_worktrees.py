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
    r"tab (\w+) lost its worktree .+, its folder (kept|gone), went on in .+ with (\w+) to ship,"
    r" and offers (\w+)$"
)


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    """`kept_folders_with_work` counts the tabs that had something to ship after their
    worktree went and Windows kept its folder: the ones that offered nothing.
    `work_without_a_button` counts those last seen offering nothing for their work, folder
    kept or gone. The last line stands, as a tab catches up with its session a few seconds
    late. A line without the folder is from a build that did not say, and is passed over."""
    with_work = set()
    last: dict[str, bool] = {}
    for line in lines:
        match = LINE.match(line.rstrip())
        if match is None or dt.datetime.fromisoformat(match[1]) < now - WINDOW:
            continue
        tab, folder, work, offer = match[2], match[3], match[4], match[5]
        if work != NOTHING and folder == "kept":
            with_work.add(tab)
        last[tab] = work != NOTHING and offer == NOTHING
    return [
        f"kept_folders_with_work = {len(with_work)}",
        f"work_without_a_button = {sum(last.values())}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    print("\n".join(report(lines, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
