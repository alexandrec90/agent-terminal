"""Which conversation an OpenCode tab takes up again, read from OpenCode's own record.

Seen from OpenCode 1.19.6: `--continue` picks the newest session of the whole repository,
its main checkout and every worktree together. After any later session elsewhere in the
repository, a worktree's tab therefore came back on that other conversation.
`--session <id>` opens the one named, and `opencode.db` says which folder each was held in.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)

# OpenCode may be writing at the time. Past this, `--continue` is the better answer.
BUSY_SECONDS = 2.0
# A subagent's session has a parent, and is no conversation of the user's.
SESSIONS = (
    "SELECT id, directory FROM session "
    "WHERE parent_id IS NULL AND time_archived IS NULL ORDER BY time_updated DESC"
)


def _comparable(folder: Path | str) -> str:
    return str(folder).replace("\\", "/").rstrip("/").casefold()


def last_session(database: Path, folder: Path | str) -> str | None:
    """The newest session held in `folder` itself, or None. Raises `sqlite3.Error` if the
    record is missing, or is not one this reads."""
    uri = f"{database.absolute().as_uri()}?mode=ro"
    opened = sqlite3.connect(uri, uri=True, timeout=BUSY_SECONDS)
    with contextlib.closing(opened) as connection:
        for session_id, held_in in connection.execute(SESSIONS):
            if _comparable(held_in) == _comparable(folder):
                return session_id
    return None


def resume_arguments(database: Path, folder: Path | str) -> list[str]:
    """What makes OpenCode take up `folder`'s conversation: none if it holds none. With no
    record to read, `--continue`, which is right while no other folder's is newer."""
    try:
        session_id = last_session(database, folder)
    except sqlite3.Error as exc:
        log.warning("could not read OpenCode's sessions in %s: %s", database, exc)
        log.info("opencode came back in %s on session %s", folder, "last")
        return ["--continue"]
    log.info("opencode came back in %s on session %s", folder, session_id or "none")
    return ["--session", session_id] if session_id else []
