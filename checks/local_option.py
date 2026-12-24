"""Whether the new-session dialog offered Local while the models were off, from the app's log.

Run by the acceptance check beside it: `python local_option.py <agent-terminal.log>` prints
`name = value` lines. Stdlib only. Tested in `tests/test_local_option_check.py`.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from collections.abc import Iterable
from pathlib import Path

WINDOW = dt.timedelta(days=14)
# Who answers when no model does: nobody, or the router's own stand-in.
NO_MODEL = {"nobody", "placeholder"}
LINE = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: "
    r"new-session dialog: local models answered by (.+), Local offered: (yes|no)$"
)


def report(lines: Iterable[str], now: dt.datetime) -> list[str]:
    off = offered_off = greyed_on = 0
    for line in lines:
        match = LINE.match(line.rstrip())
        if match is None or dt.datetime.fromisoformat(match[1]) < now - WINDOW:
            continue
        offered = match[3] == "yes"
        if match[2] in NO_MODEL:
            off += 1
            offered_off += offered
        else:
            greyed_on += not offered
    return [
        f"dialogs_with_models_off = {off}",
        f"local_offered_while_off = {offered_off}",
        f"local_greyed_while_on = {greyed_on}",
    ]


def main(argv: list[str]) -> int:
    log = Path(argv[0])
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    print("\n".join(report(lines, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
