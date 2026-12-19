"""Which Claude Code sessions a local tab started, so each is resumed as it began.

A local tab on Claude Code writes ordinary transcripts under `~/.claude/projects/`, the
same as a Claude tab's, and nothing in one says which provider answered it. Read back
from disk alone (the dialog's past sessions, a PR's "prompt on disk"), it would reopen in
a plain Claude tab and carry on with Anthropic. A session stays with whoever it began
with, so this app writes down each session id it starts locally, and every way of
reopening one asks here first.

Only sessions this app started are known: `claude --settings <profile>` run in another
terminal leaves nothing here, and reopens as a plain Claude session.

The file is `local-sessions.json` in the data directory: `{"<session id>": "<client>"}`.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from agent_terminal import agents

if TYPE_CHECKING:
    from agent_terminal.store import Tab

log = logging.getLogger(__name__)

_lock = threading.Lock()


def load(path: Path) -> dict[str, str]:
    """Every session id a local tab started, with its tool. Unreadable reads as none, and
    is said in the log: a session then reopens as plain Claude, so it is worth seeing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.error("could not read %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items() if isinstance(value, str)}


def record(path: Path, session_id: str, client: str) -> None:
    """Write down that a local tab on `client` started `session_id`. Atomic, so a crash
    mid-write leaves the last good file."""
    with _lock:
        known = load(path)
        if known.get(session_id) == client:
            return
        known[session_id] = client
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(known, indent=2), encoding="utf-8")
        os.replace(temporary, path)


def record_tabs(path: Path, tabs: Iterable[Tab]) -> None:
    """Write down the session of every local tab among `tabs` that has one, before any of
    them starts. A tab from before an earlier version wrote anything down says no tool,
    which was Claude Code."""
    for tab in tabs:
        if tab.agent == agents.LOCAL and tab.session_id:
            record(path, tab.session_id, tab.local_client or agents.CLAUDE_CLIENT)


def kind_of(known: dict[str, str], session_id: str) -> tuple[str, str | None]:
    """The tab kind a Claude Code session reopens as, and its local tool if it has one."""
    client = known.get(session_id)
    return (agents.LOCAL, client) if client else (agents.CLAUDE, None)
