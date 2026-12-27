"""The app's record of what a tab offered once its worktree was removed under it.

The acceptance check `checks/reaped-tab-offers-create-pr.toml` reads these lines. So what
is lost, and where the session went, are judged here from the tree's own `.git` and the
session's own record, never from what the board made of them: a board that misreads a
removed worktree must show in the log as work with nothing offered.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from agent_terminal import agents, gitinfo, shipping
from agent_terminal.delivery import DeliveryReader, Progress
from agent_terminal.prs import PullRequest
from agent_terminal.session_branch import SessionBranches
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

LINE = "tab %s lost its worktree %s, its folder %s, went on in %s with %s to ship, and offers %s"
NOTHING = "nothing"
# Windows leaves the folder of a worktree some process stands in, emptied of its `.git`.
# That is the case that once offered nothing, so the check tells it from the other.
KEPT = "kept"
GONE = "gone"


def went_on_in(tab: Tab, session_folder: Path | None) -> Path | None:
    """The folder a tab's session works in now, if the tab's worktree is gone and the
    session is somewhere else."""
    if not tab.worktree or not tab.cwd or session_folder is None:
        return None
    tree = Path(tab.cwd)
    if (tree / ".git").exists() or session_folder.is_relative_to(tree):
        return None
    return session_folder if session_folder.is_dir() else None


class RemovedWorktrees:
    """Logs each such tab, again only when what there is to say changes."""

    def __init__(self, sessions: SessionBranches, delivery: DeliveryReader) -> None:
        self._sessions = sessions
        self._delivery = delivery
        self._said: dict[str, tuple[str, ...]] = {}

    def look(
        self,
        tabs: Iterable[Tab],
        progress: Mapping[str, Progress],
        pr_of: Callable[[Path | None, str | None], tuple[bool, PullRequest | None]],
    ) -> None:
        """Note what each such tab has to ship, read afresh from where its session went,
        beside what it offers. `pr_of` says whether a branch's PR is known, and the PR;
        until it is, nothing can be said. Blocking: git."""
        for tab in tabs:
            folder = went_on_in(tab, self._sessions.folder(tab))
            if folder is None or tab.id not in progress:
                continue
            repository = gitinfo.main_checkout(folder)
            known, pr = pr_of(repository, gitinfo.current_branch(folder))
            if not known:
                continue
            agent = agents.trust_agent(tab.agent, tab.local_client)
            ship = shipping.ship_stage(folder)
            to_ship = self._delivery.read(folder, agent, repository, ship, pr).land
            self.note(tab, folder, to_ship, progress[tab.id].land)

    def note(self, tab: Tab, folder: Path, to_ship: str, offered: str) -> None:
        """`to_ship` is what landing `folder`'s work would take, `offered` what the tab
        shows: a land action each, or "" for none."""
        left = KEPT if Path(str(tab.cwd)).is_dir() else GONE
        said = (str(tab.cwd), left, str(folder), to_ship or NOTHING, offered or NOTHING)
        if self._said.get(tab.id) != said:
            self._said[tab.id] = said
            log.info(LINE, tab.id, *said)
