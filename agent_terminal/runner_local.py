"""What the runner does only for local tabs: wait for their models, and read the tools
that report no state of their own from their output.

Split out of `runner.py`, whose `TabRunner` calls both. Everything here runs on the
server's event loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from agent_terminal import agents, attention, gitinfo, local_models
from agent_terminal.local_models import ModelsHealth
from agent_terminal.quiet import QuietWatch
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

if TYPE_CHECKING:
    from agent_terminal.runner import LiveTab, RunnerEvents

log = logging.getLogger(__name__)


async def wait_for_models(
    live: LiveTab,
    settings: Settings,
    models: Callable[[Settings], ModelsHealth],
    events: RunnerEvents,
    is_open: Callable[[LiveTab], bool],
) -> bool:
    """Wait, saying so in the tab, until a local tab's models answer. False if the tab
    was closed meanwhile (`is_open`). Started regardless, a tool would sit on a request
    the router cannot place, with nothing on screen to say why."""
    loop = asyncio.get_running_loop()
    tab = live.tab
    said = ""
    while True:
        health = await loop.run_in_executor(None, models, settings)
        if not is_open(live):
            return False
        if health.ok:
            live.backend = health.backend
            live.status = attention.STARTING
            line = local_models.serving_text(health, settings.local_endpoint)
            if line:
                events.output(tab.id, line)
            events.changed()
            return True
        text = local_models.down_text(health, settings.local_retry_seconds)
        if text != said:
            log.warning("local tab %s: models unavailable: %s", tab.id, health.problem)
            events.output(tab.id, text)
            said = text
        if live.status != attention.NO_MODELS:
            live.status = attention.NO_MODELS
            events.changed()
        await asyncio.sleep(settings.local_retry_seconds)
        if not is_open(live):
            return False


def cut_worktree(live: LiveTab) -> str:
    """Cut the worktree a local tab's tool cannot cut for itself, and record it as the
    tab's folder. Blocking: git. Returns what went wrong, or "" if nothing did."""
    tab = live.tab
    if not agents.app_cuts_worktree(tab):
        return ""
    repository = gitinfo.main_checkout(Path(tab.project_path)) or Path(tab.project_path)
    try:
        tree = gitinfo.add_worktree(repository, agents.local_worktree_name())
    except gitinfo.GitError as exc:
        log.error("could not cut a worktree for tab %s: %s", tab.id, exc)
        return str(exc)
    tab.cwd = str(tree)
    # A new tree holds no conversation: nothing sent there yet.
    tab.updated_at = None
    return ""


def release_worktrees(closed: list[Tab]) -> None:
    """Unlock the worktrees this app cut for tabs now closed, so they can be reaped once
    their work is merged. Blocking: git. One already removed or unlocked is only logged."""
    for tab in closed:
        cut_here = tab.carried or (tab.agent == agents.LOCAL and not agents.speaks_claude(tab))
        if not cut_here or not (tab.worktree and tab.cwd):
            continue
        project = Path(tab.project_path)
        try:
            gitinfo.unlock_worktree(gitinfo.main_checkout(project) or project, Path(tab.cwd))
        except gitinfo.GitError as exc:
            log.info("did not unlock the worktree of tab %s: %s", tab.id, exc)


class QuietReader:
    """Reads a tool that reports no state from its output (`quiet.py`), and looks again
    once the output has gone quiet. A shell left when the tool returned is not read: its
    output means nothing."""

    def __init__(
        self,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
        is_open: Callable[[LiveTab], bool],
        take: Callable[[LiveTab, str], bool],
        changed: Callable[[LiveTab], None],
    ) -> None:
        self._settings = settings
        self._loop = loop
        self._is_open = is_open
        self._take = take
        self._changed = changed

    def watch(self, live: LiveTab) -> None:
        """Start reading the tab from quiet, or not, by what its tool reports."""
        silent = not agents.reports_status(live.tab) and live.status != attention.SHELL
        live.quiet = QuietWatch(self._settings.local_quiet_seconds) if silent else None

    def output(self, live: LiveTab) -> bool:
        """Take output from a watched tool, returning True if the tab changed."""
        if live.quiet is None:
            return False
        state = live.quiet.on_output(time.monotonic())
        self._arm(live, live.quiet.quiet_seconds)
        return state is not None and self._take(live, state)

    def _arm(self, live: LiveTab, delay: float) -> None:
        self.stop(live)
        live.quiet_timer = self._loop.call_later(delay, self._check, live)

    def stop(self, live: LiveTab) -> None:
        """Cancel the pending look, if any."""
        if live.quiet_timer is not None:
            live.quiet_timer.cancel()
            live.quiet_timer = None

    def _check(self, live: LiveTab) -> None:
        live.quiet_timer = None
        if not self._is_open(live) or live.quiet is None:
            return
        now = time.monotonic()
        wait = live.quiet.due_in(now)
        if wait > 0:
            # Fired early (`QuietWatch.due_in`): looked at now, it would never look again.
            self._arm(live, wait)
            return
        state = live.quiet.check(now)
        if state is not None and self._take(live, state):
            self._changed(live)
