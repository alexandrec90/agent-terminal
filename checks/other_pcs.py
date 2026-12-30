"""What the app's own log says of the other PCs' sessions it showed.

Run by the acceptance checks beside it: `python other_pcs.py <agent-terminal.log>`, which
prints `name = value` lines. Stdlib only. Tested in `tests/test_other_pcs_check.py`.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

SHOWN = re.compile(r"other PCs' sessions shown: (\d+), under their projects: (\d+)")
OFFERED = re.compile(r"new-session dialog: sessions of other PCs offered: (\d+)")
OPENED = re.compile(
    r"opened another PC's session; user had moved on: (\d), view taken from them: (\d)"
)

CLOSING = re.compile(r"^(\S+ \S+),\d+ \w+ [\w.]+: closing tab ")
STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),")
LEFT_OUT = "closed here, so not listed though open on another PC: "
COMES_BACK_WITHIN = dt.timedelta(seconds=60)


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


def closes(lines: Iterable[str], since: dt.datetime | None = None) -> list[str]:
    """The tabs closed here that another PC has open: those left out of the list, and
    those that came back to it, its count going up within a minute of a close."""
    left_out = came_back = 0
    count: int | None = None
    closed: dt.datetime | None = None
    for line in lines:
        stamp = STAMP.match(line)
        if stamp is None:
            continue
        at = dt.datetime.fromisoformat(stamp[1])
        if since is not None and at < since:
            continue
        if CLOSING.match(line):
            closed = at
        elif LEFT_OUT in line:
            left_out += 1
        elif match := SHOWN.search(line):
            shown = int(match[1])
            if closed and count is not None and shown > count:
                came_back += at - closed <= COMES_BACK_WITHIN
                closed = None
            count = shown
    return [
        f"closed_here_open_elsewhere = {left_out + came_back}",
        f"came_back_after_closing = {came_back}",
    ]


def views(lines: Iterable[str], since: dt.datetime | None = None) -> list[str]:
    """The sessions of other PCs that finished loading once the user had gone to something
    else, and those that then took the view from them."""
    moved_on = taken = 0
    for line in lines:
        stamp, match = STAMP.match(line), OPENED.search(line)
        if stamp is None or match is None:
            continue
        if since is not None and dt.datetime.fromisoformat(stamp[1]) < since:
            continue
        moved_on += int(match[1])
        taken += int(match[2])
    return [f"loaded_after_moving_on = {moved_on}", f"yanked_back = {taken}"]


def installed_at() -> dt.datetime | None:
    """When this PC last installed the app cleanly, if the job running this says."""
    text = os.environ.get("DEVKIT_ACCEPTANCE_SINCE")
    at = dt.datetime.fromisoformat(text) if text else None
    return at.astimezone().replace(tzinfo=None) if at and at.tzinfo else at


def main(argv: list[str]) -> int:
    lines = Path(argv[0]).read_text(encoding="utf-8", errors="replace").splitlines()
    since = installed_at()
    print("\n".join([*report(lines), *closes(lines, since), *views(lines, since)]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
