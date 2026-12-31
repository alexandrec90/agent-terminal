"""The tabs as records, and every change the page can ask for. Runs on the event loop."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from agent_terminal import agents, attention, folders, gitinfo, local_sessions
from agent_terminal.carry_rounds import CarryLinks
from agent_terminal.carry_sync import CarrySync
from agent_terminal.desktop import Desktop, DesktopRequests, Emit, Handler
from agent_terminal.errors import page_error_text
from agent_terminal.groups import Groups, open_folders, successor
from agent_terminal.history import HistoryLinks, SessionHistory
from agent_terminal.land_requests import LandRequests
from agent_terminal.limits import LimitLinks, LimitWatcher
from agent_terminal.ordering import Ordering
from agent_terminal.pr_board import BoardLinks, PrBoard
from agent_terminal.pr_requests import PrRequests
from agent_terminal.project_requests import ProjectRequests
from agent_terminal.scaffold import NewProjectRequests
from agent_terminal.prs import Gh
from agent_terminal.runner import LiveTab, RunnerEvents, TabRunner
from agent_terminal.runner_local import release_worktrees
from agent_terminal.sessions import LocalSessions, SessionSource
from agent_terminal.settings import Settings
from agent_terminal.sleeper import Sleeper, SleeperLinks
from agent_terminal.starts import TabStarts
from agent_terminal.store import DebouncedSaver, SidebarWidth, Snapshot, Tab, load_snapshot
from agent_terminal.terminal_requests import TerminalRequests

log = logging.getLogger(__name__)

# Resuming every agent at once slows the machine to a crawl; a gap keeps it responsive.
RESTORE_GAP_SECONDS = 0.3
# The user going to a tab or a PR, or asking for a tab. One asked for before the latest of
# these, and slow to come, opens without taking them to it.
MOVES = frozenset(
    {
        "activate",
        "create",
        "resume_session",
        "pr_view",
        "pr_resume",
        "carry_open",
        "carry_copy",
    }
)


def describe_tab(tab: Tab) -> str:
    """One tab as the log names it: enough to tell which it was once it is gone."""
    return f"{tab.id} ({tab.project}, {tab.title or 'untitled'!r})"


async def log_page_error(message: dict[str, Any]) -> None:
    """What the page's own scripts raised."""
    log.error("page error: %s", page_error_text(message))


def switch_view(
    tabs: list[Tab], leaving: str | None, arriving: str | None, show: bool = True
) -> str | None:
    """Move the user's eye from one tab to another, returning the new active id. Both
    count as read: the one arrived at, and the one left, whose turn may have finished
    while the user sat on it. Without `show` the eye stays, if it is on a tab at all."""
    if not show and leaving is not None:
        return leaving
    for tab in tabs:
        if tab.id in (leaving, arriving):
            tab.attention = attention.seen(tab.attention)
    return arriving


def first_active(tabs: list[Tab], saved: str | None) -> str | None:
    """The tab to show on a restore: the one saved as active, or the first if it is gone."""
    if any(tab.id == saved for tab in tabs):
        return saved
    return tabs[0].id if tabs else None


def tab_state(
    tab: Tab, live: LiveTab, settings: Settings, board: PrBoard, carry: CarrySync
) -> dict[str, Any]:
    """One tab as the page draws it: its record, its process's state, its PR's, and where
    else its session went on."""
    return {
        **tab.to_dict(),
        "status": live.status,
        "awaiting_trust": live.awaiting_trust,
        "limited_until": live.limited_until,
        "backend": live.backend,
        "resumes_after_limit": settings.resume_after_limit,
        **board.tab_fields(tab),
        **carry.tab_fields(tab),
    }


def carry_links(manager: TabManager, emit: Emit) -> CarryLinks:
    """How the sessions of the user's other PCs reach the tabs."""
    return CarryLinks(
        tabs=lambda: manager._tabs,
        live=lambda: manager.runner.live,
        active_id=lambda: manager._active_id,
        redraw=manager._emit_state,
        saved=manager._on_changed,
        emit=emit,
        moves=lambda: manager._moves,
        open=manager._open_or_show,
        restart=manager.sleeper.restart,
        close=lambda tab: manager._close_tabs([tab]),
    )


class TabManager:
    """Owns the tabs. `emit` sends a message to the page and must not block."""

    def __init__(
        self,
        settings: Settings,
        emit: Emit,
        loop: asyncio.AbstractEventLoop,
        sessions: SessionSource | None = None,
        desktop: Desktop | None = None,
        handlers: dict[str, Handler] | None = None,
    ) -> None:
        """`sessions` is where the tabs' processes live, in this process by default.
        `handlers` answers message types beyond the tabs': the app's own."""
        self._settings = settings
        self._emit = emit
        self._loop = loop
        self._desktop = desktop or Desktop()
        self._tabs: list[Tab] = []
        self._active_id: str | None = None
        self._moves = 0
        self._ordering = Ordering(lambda: self._tabs, self._on_changed)
        self._groups = Groups(self._on_changed)
        self._sidebar = SidebarWidth(self._on_changed)
        self._restored = False
        self._saver = DebouncedSaver(loop, settings.state_file, self._snapshot)
        self.sessions: SessionSource = sessions or LocalSessions()
        events = RunnerEvents(
            self._on_output,
            self._on_changed,
            self._on_clean_exit,
            lambda tab_id: emit({"type": "reset", "id": tab_id}),
            lambda tab: self.carry.before_start(tab),
        )
        self.runner = TabRunner(settings, loop, self.sessions, events)
        self._terminal = TerminalRequests(self.runner, self._desktop, loop, emit, self._tab)
        wake = SleeperLinks(
            lambda: self._active_id, lambda: self._terminal.size, events.changed, events.reset
        )
        self.sleeper = Sleeper(settings, loop, self.runner, wake)
        self.limits = LimitWatcher(
            settings, loop, self.runner, LimitLinks(events.changed, self.sleeper.wake)
        )
        self.carry = CarrySync(settings, carry_links(self, emit))
        gh = Gh(settings)
        links = BoardLinks(lambda: list(self._tabs), self._emit_state)
        self.board = PrBoard(settings, loop, links, gh)
        self._starts = TabStarts(loop, self.runner, self._terminal, self.board)
        self._pr_requests = PrRequests(self.board, gh, loop, emit, self._open_or_show)
        self._projects = ProjectRequests(
            settings, emit, loop, self._desktop, gh, lambda: open_folders(self._tabs)
        )
        past = HistoryLinks(lambda: self._tabs, self._open_or_show, self.carry.shelf.past)
        history = SessionHistory(settings, self.board, loop, emit, past)
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[None]]] = {
            "hello": self._on_hello,
            "create": self._on_create,
            "close": lambda message: self._close_tabs([self._tab(message["id"])]),
            # Its PRs go too: a group with nothing but PRs is closed by hiding it.
            "close_group": lambda message: self._close_tabs(
                self._groups.close(message, self._tabs)
            ),
            "fold_group": self._groups.on_fold,
            "sidebar_width": self._sidebar.on_width,
            "activate": self._on_activate,
            "toggle_park": self._on_toggle_park,
            "page_error": log_page_error,
            **self._terminal.handlers(),
            **DesktopRequests(settings, emit, loop, self._desktop).handlers(),
            **self._pr_requests.handlers(),
            **LandRequests(self.board, self.runner, self._tab).handlers(),
            **history.handlers(),
            **self.carry.handlers(),
            **self._ordering.handlers(),
            **self._projects.handlers(),
            **NewProjectRequests(settings, emit, loop, self._projects.send_projects).handlers(),
            **(handlers or {}),
        }

    async def handle(self, message: dict[str, Any]) -> None:
        """Apply one message. An unknown type or a tab already closed is logged and
        dropped: both are ordinary when a click races a process exit. What the machine
        refuses -- a file, a process, a terminal -- is logged with its traceback, and the
        app carries on. A bug in the app itself is raised, so it is seen."""
        handler = self._handlers.get(message.get("type", ""))
        if handler is None:
            log.warning("unknown message: %r", message.get("type"))
            return
        self._moves += message["type"] in MOVES
        try:
            await handler(message)
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("dropped %s message: %r", message.get("type"), exc)
        except (OSError, RuntimeError):
            log.exception("%s message failed", message.get("type"))

    async def _on_hello(self, message: dict[str, Any]) -> None:
        self._terminal.take_size(message)
        self._projects.send_projects()
        if self._restored:
            # The page is back, after the PC slept or a reload. Output on its way as the
            # connection went is lost, so every process repaints its screen.
            self._emit_state()
            for tab_id, live in self.runner.live.items():
                if not live.tab.asleep:
                    live.size = self._terminal.size
                    self.runner.redraw(tab_id)
            return
        self._restored = True
        self.board.start()
        await self._restore()
        self.sleeper.start()
        self.limits.start()

    async def _on_create(self, message: dict[str, Any]) -> None:
        agent = message["agent"]
        if agent not in agents.AGENTS:
            raise ValueError(f"unknown agent {agent!r}")
        folder = folders.resolve_folder(message["path"])
        if not folder.is_dir():
            raise ValueError(f"not a folder: {folder}")
        waited = message.get("start_wait_ms")
        if isinstance(waited, int):  # read by `checks/page_link.py`
            log.info("new session from a group: Start was ready after %d ms", waited)
        # A local tab keeps the tool it opened with, whatever the setting becomes.
        client = folders.client_for(self._settings, agent)
        wanted = bool(message.get("worktree"))
        can_cut = await self._loop.run_in_executor(None, folders.can_cut_worktree, folder)
        worktree = wanted and can_cut
        # A worktree is the repository's, whichever of its folders the user chose: that
        # is where `claude -w` makes it from, and so where the tab finds it again.
        scope = gitinfo.main_checkout(folder) or folder if worktree else folder
        tab = Tab(
            id=uuid.uuid4().hex,
            project=folders.display_name(scope),
            project_path=str(scope),
            agent=agent,
            created_at=time.time(),
            worktree=worktree,
            session_id=agents.new_session_id(agent, client),
            local_client=client,
        )
        await self._open(tab)

    async def _open(self, tab: Tab, show: bool = True) -> None:
        file = self._settings.local_sessions_file
        await self._loop.run_in_executor(None, local_sessions.record_tabs, file, [tab])
        self._tabs.append(tab)
        self._ordering.place(tab.project_path)
        self._active_id = switch_view(self._tabs, self._active_id, tab.id, show)
        self._groups.opened(tab.project_path)
        self.runner.add(tab)
        self._on_changed()
        await self._starts.start(tab)
        await self.board.scan()

    async def _open_or_show(self, tab: Tab, show: bool = True) -> None:
        """Open a tab resuming a session, or go to the tab that already has it. Without
        `show`, the user stays on the tab they are on."""
        existing = next((t for t in self._tabs if t.session_id == tab.session_id), None)
        if existing is not None:
            self._active_id = switch_view(self._tabs, self._active_id, existing.id, show)
            self._on_changed()
            return
        await self._open(tab, show)

    async def _close_tabs(self, leaving: list[Tab]) -> None:
        """Close tabs at once. The active one hands over to the nearest left, the next first."""
        heir = successor(self._tabs, self._active_id, leaving)
        gone = {tab.id for tab in leaving}
        for tab in leaving:
            # The record of a close, to tell a tab that came back from one never closed.
            log.info("closing tab %s", describe_tab(tab))
        self._tabs = [tab for tab in self._tabs if tab.id not in gone]
        if heir != self._active_id:
            self._active_id = switch_view(self._tabs, None, heir)
        stopping = [self._loop.create_task(self.runner.close(tab_id)) for tab_id in gone]
        self._on_changed()
        await asyncio.gather(*stopping)
        await self._loop.run_in_executor(None, release_worktrees, leaving)

    async def _on_activate(self, message: dict[str, Any]) -> None:
        arriving = self._tab(message["id"]).id
        self._active_id = switch_view(self._tabs, self._active_id, arriving)
        self._on_changed()

    async def _on_toggle_park(self, message: dict[str, Any]) -> None:
        tab = self._tab(message["id"])
        tab.parked = not tab.parked
        self._on_changed()

    def _tab(self, tab_id: str) -> Tab:
        for tab in self._tabs:
            if tab.id == tab_id:
                return tab
        raise KeyError(tab_id)

    def _on_output(self, tab_id: str, text: str) -> None:
        self._emit({"type": "output", "id": tab_id, "data": text})

    def _on_changed(self) -> None:
        # Here, as every way of going to a tab ends in this.
        self.sleeper.wake_active()
        self._saver.schedule()
        self._emit_state()

    def _on_clean_exit(self, tab_id: str) -> None:
        log.info("tab %s: its agent exited cleanly, so the tab closes", tab_id)
        self._loop.create_task(self.handle({"type": "close", "id": tab_id}))

    def _emit_state(self) -> None:
        live = self.runner.live
        shown = [tab for tab in self._tabs if tab.id in live]
        parts = (self._settings, self.board, self.carry)
        self._emit(
            {
                "type": "state",
                "active_id": self._active_id,
                "tabs": [tab_state(tab, live[tab.id], *parts) for tab in shown],
                "group_order": self._ordering.group_order,
                "prs": self.board.plain_prs(),
                "sidebar_width": self._sidebar.value,
                **self._groups.state_fields(),
            }
        )

    def _snapshot(self) -> Snapshot:
        groups = self._groups.fields()
        return Snapshot(
            tabs=self._tabs,
            active_id=self._active_id,
            group_order=self._ordering.group_order,
            folded=groups["folded"],
            hidden=groups["hidden"],
            kept=groups["kept"],
            sidebar_width=self._sidebar.value,
        )

    async def _restore(self) -> None:
        """Bring back the saved tabs: each one's process if it outlived the last window,
        and a resumed agent if not. One left asleep stays so, unless it is on screen."""
        snapshot = load_snapshot(self._settings.state_file)
        self._tabs = snapshot.tabs
        log.info("restoring %d tabs from %s", len(self._tabs), self._settings.state_file)
        for tab in self._tabs:
            log.info("restoring tab %s", describe_tab(tab))
        # Local tabs saved before their sessions were written down.
        file = self._settings.local_sessions_file
        await self._loop.run_in_executor(None, local_sessions.record_tabs, file, self._tabs)
        self._ordering.restore(snapshot.group_order)
        self._groups.restore(snapshot.folded, snapshot.hidden, snapshot.kept, self._tabs)
        self._sidebar.value = snapshot.sidebar_width
        self._active_id = first_active(self._tabs, snapshot.active_id)
        survivors = await self.sessions.survivors()
        # From here to the screens, nothing awaits: what an adopted process says next
        # must reach the page after its screen, not before.
        adopted = []
        for tab in self._tabs:
            survivor = survivors.pop(tab.id, None)
            tab.asleep = tab.asleep and survivor is None and tab.id != self._active_id
            if survivor is None:
                self.runner.add(tab)
            else:
                self.runner.adopt(tab, survivor).size = self._terminal.size
                adopted.append((tab.id, survivor.screen))
        self._emit_state()
        for tab_id, screen in adopted:
            # `replay`: the terminal answers queries in old output as it parses it, and
            # those answers must not reach the process as keystrokes.
            self._emit({"type": "output", "id": tab_id, "data": screen, "replay": True})
            self.runner.redraw(tab_id)
        for leftover in survivors.values():
            log.info("ending process %s: its tab was closed", leftover.key)
            await self.sessions.discard(leftover)
        kept = {tab_id for tab_id, _ in adopted}
        ended = [tab for tab in self._tabs if tab.id not in kept and not tab.asleep]
        await self._starts.start_each(ended, RESTORE_GAP_SECONDS)

    async def shutdown(self, keep_processes: bool = False) -> None:
        """Save, then end every process. The records stay, which is what brings the tabs
        back next time; only the tab's own "x" forgets one.

        `keep_processes` is a restart's: every process is left running in the session
        host, with what the next window needs to carry on with it."""
        self.board.stop()
        self.sleeper.stop()
        self.limits.stop()
        self.carry.stop()
        self._starts.stop()
        await self.runner.find_unfound_sessions()
        self._saver.save_now()
        saved = ", ".join(tab.id for tab in self._tabs) or "none"
        log.info("saved %d tabs at shutdown: %s", len(self._tabs), saved)
        if keep_processes:
            self.runner.remember_all()
            await self.sessions.detach()
        else:
            await self.runner.close_all()
            await self.sessions.shutdown()
        await self.carry.rounds.finish(paused=not keep_processes)  # last: it wants them ended
