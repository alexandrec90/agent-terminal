"""Whether each OpenCode tab came back on its own folder's conversation: the app's log of
the session it opened, held against OpenCode's own database.

Run by the acceptance check beside it: `python opencode_returns.py <agent-terminal.log>
<opencode.db>` prints `name = value` lines, and `python opencode_returns.py --switch
<opencode.db>` prints `on = 1` once OpenCode has been used on this PC. Stdlib only.
Tested in `tests/test_opencode_returns_check.py`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import re
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

WINDOW = dt.timedelta(days=14)
LINE = re.compile(
    r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ [\w.]+: "
    r"opencode came back in (.+) on session (\S+)$"
)


class Session(NamedTuple):
    id: str
    folder: str
    created: dt.datetime


def comparable(folder: str) -> str:
    return folder.replace("\\", "/").rstrip("/").casefold()


def sessions(database: Path) -> list[Session]:
    """Every conversation OpenCode holds, but the ones its subagents had."""
    uri = f"{database.absolute().as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as connection:
        rows = connection.execute(
            "SELECT id, directory, time_created FROM session WHERE parent_id IS NULL"
        ).fetchall()
    return [Session(i, comparable(d), dt.datetime.fromtimestamp(c / 1000)) for i, d, c in rows]


def report(lines: Iterable[str], held: list[Session], now: dt.datetime) -> list[str]:
    """`opencode_returns` counts the tabs that had a conversation to come back to, and
    `lost_conversations` those opened on anything but one of their own folder's."""
    returns = lost = 0
    for line in lines:
        match = LINE.match(line.rstrip())
        if match is None:
            continue
        at = dt.datetime.fromisoformat(match[1])
        folder = comparable(match[2])
        own = {s.id for s in held if s.folder == folder and s.created <= at}
        if at < now - WINDOW or not own:
            continue
        returns += 1
        lost += match[3] not in own
    return [f"opencode_returns = {returns}", f"lost_conversations = {lost}"]


def main(argv: list[str]) -> int:
    if argv[0] == "--switch":
        print(f"on = {int(Path(argv[1]).is_file())}")
        return 0
    log, database = Path(argv[0]), Path(argv[1])
    held = sessions(database) if database.is_file() else []
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    print("\n".join(report(lines, held, dt.datetime.now())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
