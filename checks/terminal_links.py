"""Whether the hyperlinks clicked in tabs opened, from the app's own log.

Run by the acceptance check `terminal-links-open.toml`: `python terminal_links.py
<agent-terminal.log>` prints `name = value` lines. Stdlib only. Tested in
`tests/test_terminal_links_check.py`.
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
    r"hyperlink clicked in a tab, opened: (yes|no)"
)


def clicks(lines: Iterable[str], since: dt.datetime) -> list[str]:
    """Whether each hyperlink clicked from `since` on opened, "yes" or "no"."""
    found = []
    for line in lines:
        match = LINE.match(line)
        if match is not None and dt.datetime.fromisoformat(match[1]) >= since:
            found.append(match[2])
    return found


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    seen = clicks(lines, now - WINDOW)
    return [f"hyperlinks_clicked = {len(seen)}", f"hyperlinks_not_opened = {seen.count('no')}"]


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
