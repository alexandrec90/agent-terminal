"""Sessions with no tab, for the user's other PCs: which of this PC's to save for them, and
which of theirs a group here can offer beside its own (`history.py`).

Everything here blocks: disk and git.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from agent_terminal import agents, carry, gitinfo, history
from agent_terminal.carry import Entry, Known
from agent_terminal.history import PastSession, TreeFacts
from agent_terminal.projects import list_projects
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

# How far back this PC's sessions are saved for the others.
PAST_SECONDS = 30 * 24 * 3600.0
# One written to since may be mid-turn, in a terminal that is not this app's.
SETTLED_SECONDS = 600.0
# A longer transcript would hold up the saving of the tabs that are open.
MAX_BYTES = 50 * 1024 * 1024


def past_folders(settings: Settings, tabs: Iterable[Tab]) -> list[Path]:
    """Every folder a group may be in: the projects, the folder holding them, and each
    tab's own."""
    found = [settings.projects_root]
    found += [Path(project.path) for project in list_projects(settings.projects_root)]
    found += [Path(tab.project_path) for tab in tabs]
    return [folder for folder in dict.fromkeys(found) if folder.is_dir()]


def _size_to_save(settings: Settings, session_id: str, known: Known | None) -> int:
    """How long the session's transcript is, or 0 if all of it is saved already."""
    transcript = agents.claude_transcript(settings.claude_home, session_id)
    size = transcript.stat().st_size if transcript else 0
    return size if known is None or known.entry.parts[-1].end < size else 0


def to_save(settings: Settings, tabs: list[Tab], known: dict[str, Known]) -> list[Tab]:
    """This PC's recent sessions that no tab has open and the store lacks, the latest
    first, each as the tab that would resume it."""
    now = time.time()
    open_ids = {tab.session_id for tab in tabs if tab.session_id}
    found: dict[str, Tab] = {}
    for folder in past_folders(settings, tabs):
        for session in history.list_sessions(settings, folder, open_ids):
            age = now - session.last_active
            if session.session_id in found or not SETTLED_SECONDS < age < PAST_SECONDS:
                continue
            at = session.last_active
            tab = replace(history.tab_for(session, folder), created_at=at, updated_at=at)
            if not carry.can_carry(tab):
                continue
            size = _size_to_save(settings, session.session_id, known.get(session.session_id))
            if size > MAX_BYTES:
                log.info("session %s is too long to save: %d bytes", session.session_id, size)
            elif size:
                found[session.session_id] = tab
    return sorted(found.values(), key=lambda tab: tab.updated_at or 0.0, reverse=True)


def offered(entries: Iterable[Entry], folder: Path) -> list[tuple[PastSession, TreeFacts]]:
    """The saved sessions that belong to `folder`'s group, the latest first, with what
    there is to know of where each ran: its worktree need not be on this PC."""
    repository = gitinfo.main_checkout(folder)
    scope = {folder, repository or folder}
    found = []
    for entry in entries:
        tab = entry.tab
        if Path(tab["project_path"]) not in scope:
            continue
        session = PastSession(
            agent=tab["agent"],
            session_id=entry.session_id,
            tree=Path(tab.get("cwd") or tab["project_path"]),
            last_active=tab.get("updated_at") or tab["created_at"],
            title=tab.get("title") or "",
            local_client=tab.get("local_client"),
            machine=carry.short_name(entry.machine),
            version=entry.version,
        )
        branch = entry.work.branch if entry.work else None
        found.append((session, TreeFacts(repository, branch, "")))
    found.sort(key=lambda pair: pair[0].last_active, reverse=True)
    return found[: history.MAX_SESSIONS]
