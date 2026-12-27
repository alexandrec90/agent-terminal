"""Which screen each Claude tab came up on, from the app's own log.

Run by the acceptance check beside it: `python claude_screen.py <agent-terminal.log>`
prints `name = value` lines, and `python claude_screen.py --switch <settings.json>` prints
`on = 1` while the owner's Claude settings ask for the fullscreen renderer. Stdlib only.
Tested in `tests/test_claude_screen_check.py`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
# Builds before 2026-12-27 logged "came up on the ... screen", judged 30 ms too soon where
# Claude had asked for trust first: a tab in the home folder read as classic at every start
# and was fullscreen. Those lines say nothing either way, so they are not read.
LINE = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: claude tab \w+ settled on the (\w+) screen"
)


def screens(lines: Iterable[str], since: dt.datetime) -> list[str]:
    """`fullscreen` or `classic`, for each Claude start logged from `since` on."""
    found = []
    for line in lines:
        match = LINE.match(line)
        if match is not None and dt.datetime.fromisoformat(match[1]) >= since:
            found.append(match[2])
    return found


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    seen = screens(lines, now - WINDOW)
    return [f"claude_starts = {len(seen)}", f"classic_starts = {seen.count('classic')}"]


def wants_fullscreen(settings: Path) -> bool:
    """True if Claude Code's user settings choose the fullscreen renderer."""
    try:
        chosen = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(chosen, dict) and chosen.get("tui") == "fullscreen"


def main(argv: list[str]) -> int:
    if argv[0] == "--switch":
        print(f"on = {int(wants_fullscreen(Path(argv[1])))}")
        return 0
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
