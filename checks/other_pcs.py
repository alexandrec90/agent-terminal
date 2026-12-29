"""What the app's own log says of the other PCs' sessions it showed.

Run by the acceptance check beside it: `python other_pcs.py <agent-terminal.log>`, which
prints `name = value` lines. Stdlib only. Tested in `tests/test_other_pcs_check.py`.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path

SHOWN = re.compile(r"other PCs' sessions shown: (\d+), under their projects: (\d+)")
OFFERED = re.compile(r"new-session dialog: sessions of other PCs offered: (\d+)")


def report(lines: Iterable[str]) -> list[str]:
    """Only a version that groups them logs either line, so no older one is counted."""
    outside = dialogs = 0
    for line in lines:
        if match := SHOWN.search(line):
            outside = max(outside, int(match[1]) - int(match[2]))
        elif match := OFFERED.search(line):
            dialogs += int(match[1]) > 0
    return [
        f"sessions_outside_their_project = {outside}",
        f"dialogs_offering_other_pcs = {dialogs}",
    ]


def main(argv: list[str]) -> int:
    with Path(argv[0]).open(encoding="utf-8", errors="replace") as handle:
        print("\n".join(report(handle)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
