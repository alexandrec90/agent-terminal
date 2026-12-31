"""The running half of the tabs: one process per tab, and what it says about itself.

Everything here runs on the server's event loop except `receive`, which may run on a
tab's reader thread and hops onto the loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_terminal import agents, attention, local_models, pausing, trust
from agent_terminal.attention import OscScanner, Presence
from agent_terminal.codex_sessions import CodexSessionFinder
from agent_terminal.local_models import ModelsHealth
from agent_terminal.pty_session import SpawnError
from agent_terminal.quiet import QuietWatch
from agent_terminal.runner_local import (
    QuietReader,
    cut_worktree,
    release_worktrees,
    wait_for_models,
)
from agent_terminal.sessions import Session, SessionSource, Survivor
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

log = logging.getLogger(__name__)

DECLINED_NOTE = "\r\nThis folder wasn't trusted, so no worktree was made.\r\n"
# Claude saves a yes to its trust screen just after it reports itself up (`trust.py`), so
# the process that asked is kept this long at most for the record to be there.
TRUST_SAVED_SECONDS = 5.0
TRUST_POLL_SECONDS = 0.05
# Between the two resizes of `redraw`: long enough that the process sees two changes.
REDRAW_GAP_SECONDS = 0.15
# What Claude Code's fullscreen renderer writes first: entering the alternate screen.
ALTERNATE_SCREEN = "\x1b[?1049h"
# Claude Code 2.1.352 records each fullscreen launch as booting until ten seconds after
# its interface is up, and one that dies before then as a crash of the renderer: the
# machine's next Claude starts classic, and repeated ones turn fullscreen off for good.
# Its first status report comes as the interface is up, so a tab closed sooner has its
# process ended this long after that report, or this long after its launch with none.
BOOTED_AFTER_REPORT_SECONDS = 12.0
BOOTED_AFTER_LAUNCH_SECONDS = 30.0
# How long after its first report a start may still enter the alternate screen.
SCREEN_SETTLES_SECONDS = 5.0
# Read by `checks/claude_screen.py`.
SCREEN_LINE = "claude tab %s settled on the %s screen"


class ScreenWatch:
    """Whether a start has entered the alternate screen, in output cut into any chunks.
    Claude Code does so before its first status report when it renders fullscreen, or,
    when it had to ask for trust first, some 30 ms after it (2.1.358)."""

    def __init__(self) -> None:
        self.entered = False
        # Claude has reported itself up, so a verdict is due.
        self.reported = False
        self._tail = ""

    def feed(self, text: str) -> None:
        if self.entered:
            return
        joined = self._tail + text
        self.entered = ALTERNATE_SCREEN in joined
        self._tail = joined[-(len(ALTERNATE_SCREEN) - 1) :]


@dataclass
class LiveTab:
    """A tab's process, and the status that lasts only as long as it does."""

    tab: Tab
    session: Session
    scanner: OscScanner = field(default_factory=OscScanner)
    status: str = attention.STARTING
    started_at: float = field(default_factory=time.time)
    user_engaged: bool = False
    # The agent has finished a turn in this process: past its start, like `user_engaged`.
    turned: bool = False
    # On the agent's trust screen. Claude reports `blocked` there; a state past it ends it.
    awaiting_trust: bool = False
    # Claude is running plain only to ask, and the tab's real start waits on the answer.
    worktree_after_trust: bool = False
    size: tuple[int, int] = (0, 0)
    # Unsent text in the prompt, which ending the process would lose.
    drafting: bool = False
    # When the user or the agent last did something, on the monotonic clock.
    used_at: float = field(default_factory=time.monotonic)
    # When the usage limit holding the session resets, in epoch seconds (`limits.py`).
    limited_until: float | None = None
    # The limit the tab was last sent back to work after, so it is sent once.
    resumed_for: float | None = None
    # A Claude start not yet judged fullscreen or classic, which the app's log records.
    screen: ScreenWatch | None = None
    # Until when, on the monotonic clock, ending a fullscreen Claude start would count as
    # a failed boot: see `BOOTED_AFTER_REPORT_SECONDS`. None for anything else.
    booting_until: float | None = None
    # For a local tool that reports no state of its own, and the check it waits on.
    quiet: QuietWatch | None = None
    quiet_timer: asyncio.TimerHandle | None = None
    # A local tab's: the router's name for the backend that answered at its start.
    backend: str = ""
    # Resumed with the message to carry on with a paused turn, and not at work on it yet.
    carrying_on: bool = False


def state_of(live: LiveTab) -> dict[str, Any]:
    """What a later window needs to carry on with this tab's process."""
    return {
        "status": live.status,
        "started_at": live.started_at,
        "user_engaged": live.user_engaged,
        "turned": live.turned,
        "awaiting_trust": live.awaiting_trust,
        "worktree_after_trust": live.worktree_after_trust,
        "drafting": live.drafting,
        "rows": live.size[0],
        "cols": live.size[1],
    }


def restore_state(live: LiveTab, state: dict[str, Any]) -> None:
    """Set a tab back to what `state_of` recorded. Anything missing keeps its default."""
    live.status = str(state.get("status", attention.STARTING))
    live.started_at = float(state.get("started_at", live.started_at))
    live.user_engaged = bool(state.get("user_engaged", False))
    live.turned = bool(state.get("turned", False))
    live.awaiting_trust = bool(state.get("awaiting_trust", False))
    live.worktree_after_trust = bool(state.get("worktree_after_trust", False))
    live.drafting = bool(state.get("drafting", False))
    live.size = (int(state.get("rows", 0)), int(state.get("cols", 0)))


def _seen(live: LiveTab) -> tuple[object, ...]:
    """What of a tab the page shows, to tell whether a state changed it."""
    tab = live.tab
    return (live.status, tab.attention, tab.parked, tab.title, live.awaiting_trust)


def judge_screen(live: LiveTab, state: str) -> ScreenWatch | None:
    """Log, once a Claude start first reports itself up, that it came up fullscreen. One
    not on the alternate screen yet may be about to enter it, so its watch is returned,
    for `note_screen` to be called with after `SCREEN_SETTLES_SECONDS`.

    Its trust screen comes first and may be drawn either way, so it is not judged, nor is
    the `clear` that ends it. A `clear` after the report is Claude gone."""
    watch = live.screen
    if watch is None or state == attention.BLOCKED:
        return None
    if state == "clear":
        if watch.reported:
            live.screen = None
        return None
    if watch.reported:
        return None
    watch.reported = True
    if live.booting_until is not None:
        booted = time.monotonic() + BOOTED_AFTER_REPORT_SECONDS
        live.booting_until = min(live.booting_until, booted)
    if not watch.entered:
        return watch
    note_screen(live, watch)
    return None


def note_screen(
    live: LiveTab, watch: ScreenWatch, is_open: Callable[[LiveTab], bool] = lambda _live: True
) -> None:
    """Log which renderer the start `watch` belongs to is on, unless that start is over."""
    if live.screen is not watch or not is_open(live):
        return
    live.screen = None
    log.info(SCREEN_LINE, live.tab.id, "fullscreen" if watch.entered else "classic")


def _settle(live: LiveTab, before: tuple[object, ...]) -> bool:
    """Whether the tab changed since `before` (`_seen`), dating the change and noting
    whether its agent is now mid-turn."""
    pausing.note_state(live)
    changed = before != _seen(live)
    # Only once the user has typed here: a restored session settling, or Codex saying
    # `working` on every start, is the app's doing and not news.
    if changed and live.user_engaged:
        live.tab.updated_at = time.time()
    return changed


def note_untyped_turn(live: LiveTab, before: Presence, state: str, after: Presence) -> None:
    """Log a turn nobody typed that a Claude tab began while flagged finished, and what
    the tab shows then: `checks/claude-untyped-turn-shows-working.toml` reads it."""
    if state != attention.WORKING or live.user_engaged or before.attention != attention.FINISHED:
        return
    if agents.speaks_claude(live.tab):
        log.info(
            "claude tab %s began a turn nobody typed while flagged finished, and shows %s",
            live.tab.id,
            after.attention or attention.WORKING,
        )


def note_dismissed_prompt(live: LiveTab, before: Presence, state: str, after: Presence) -> None:
    """Log a prompt the user left unanswered (Escape), and what the tab shows then:
    `checks/dismissed-prompt-stops-asking.toml` reads it. The trust screen is answered,
    not dismissed, so it is not one."""
    if state != attention.IDLE or before.status != attention.BLOCKED or live.awaiting_trust:
        return
    log.info(
        "tab %s left a prompt unanswered, and shows %s",
        live.tab.id,
        after.attention or attention.IDLE,
    )


def reported_state(live: LiveTab, payload: str) -> str | None:
    """The agent's state in an OSC payload, if it is one. The `clear` an agent sends as its
    trust screen closes is none: it comes with either answer, and what follows says which."""
    state = attention.parse_program_state(payload)
    if state == "clear" and live.awaiting_trust and payload != attention.SHELL_RETURNED:
        return None
    return state


def _is_trusted(settings: Settings, tab: Tab, folder: str) -> bool:
    asks = agents.trust_agent(tab.agent, tab.local_client)
    return trust.is_trusted(settings, asks, Path(folder))


async def trust_saved(settings: Settings, tab: Tab) -> None:
    """Wait for the agent to have recorded that it trusts the tab's project. One that never
    does is not waited on for good: its next start says for itself what is wrong."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TRUST_SAVED_SECONDS
    while not await loop.run_in_executor(None, _is_trusted, settings, tab, tab.project_path):
        if loop.time() >= deadline:
            log.warning("tab %s: no trust recorded for %s", tab.id, tab.project_path)
            return
        await asyncio.sleep(TRUST_POLL_SECONDS)


def first_launch(settings: Settings, live: LiveTab, prompt: str | None = None) -> agents.Launch:
    """The tab's start, or the step before it. `claude -w` in a folder not yet trusted
    exits instead of asking, so Claude runs plain to ask and `TabRunner._reopen` follows."""
    tab = live.tab
    launch = agents.launch_for(tab, settings, prompt or pausing.prompt_for(tab))
    if launch.resumes:
        pausing.note_start(live)
        return launch
    if _is_trusted(settings, tab, launch.cwd):
        return launch
    live.awaiting_trust = True
    if agents.speaks_claude(tab) and launch.makes_worktree:
        live.worktree_after_trust = True
        return agents.claude_trust_launch(tab, settings)
    return launch


def to_loop(loop: asyncio.AbstractEventLoop, callback: Callable[..., None], *args: Any) -> None:
    """Hop to the event loop, which may already have stopped during shutdown."""
    try:
        loop.call_soon_threadsafe(callback, *args)
    except RuntimeError:
        log.debug("event loop closed; dropped %s", callback)


async def nothing_first(_tab: Tab) -> None:
    """For a runner whose tabs' sessions live on this PC alone."""


@dataclass(frozen=True)
class RunnerEvents:
    """What the manager hears. All of it arrives on the event loop."""

    output: Callable[[str, str], None]
    changed: Callable[[], None]
    clean_exit: Callable[[str], None]
    # A tab's terminal starts over: a new process, so the old screen means nothing.
    reset: Callable[[str], None]
    # Awaited before each start, while no process here has the session: takes up what
    # another PC did with it (`carry_sync.py`).
    before_start: Callable[[Tab], Awaitable[None]] = nothing_first


def _keep(live: LiveTab, events: RunnerEvents) -> None:
    """Keep a changed tab's state with its process too, for a window that comes back
    without a goodbye, and tell the manager."""
    live.session.remember(state_of(live))
    events.changed()


class ClaudeTreeFinder:
    """Finds the worktree Claude named for itself, for a tab that asked for one."""

    def __init__(
        self, claude_home: Path, loop: asyncio.AbstractEventLoop, changed: Callable[[], None]
    ) -> None:
        self._claude_home = claude_home
        self._loop = loop
        self._changed = changed
        self._finding: set[str] = set()

    def look_for(self, tab: Tab) -> None:
        """Start a search unless one is running. Claude writes its transcript on the
        first message, so a tab not found now is looked for on its next status change."""
        if tab.id in self._finding or not tab.session_id:
            return
        self._finding.add(tab.id)
        self._loop.create_task(self.search(tab, tab.session_id))

    async def search(self, tab: Tab, session_id: str) -> None:
        """Record the worktree, once the session's transcript says where it is."""
        find = agents.claude_session_tree
        try:
            tree = await self._loop.run_in_executor(None, find, self._claude_home, session_id)
        finally:
            self._finding.discard(tab.id)
        if tree and not tab.cwd:
            tab.cwd = tree
            self._changed()


class LateEnds:
    """Closed tabs whose Claude is left to finish booting, each ended once it has: ending
    one sooner would cost the next start its fullscreen."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._waiting: dict[str, tuple[LiveTab, asyncio.TimerHandle]] = {}

    def defer(self, live: LiveTab) -> bool:
        """Have a closed tab's process ended once it has booted, returning False, with
        nothing done, for one that has booted already."""
        wait = (live.booting_until or 0.0) - time.monotonic()
        if wait <= 0:
            return False
        tab_id = live.tab.id
        log.info("ending closed tab %s's claude in %.0f s, once it has booted", tab_id, wait)
        timer = self._loop.call_later(wait, self._end, tab_id)
        self._waiting[tab_id] = (live, timer)
        return True

    def _end(self, tab_id: str) -> None:
        ending = self._waiting.pop(tab_id, None)
        if ending is not None:
            self._loop.run_in_executor(None, ending[0].session.close)

    def take_all(self) -> list[LiveTab]:
        """Every tab still waiting, its timer cancelled, for the caller to end now."""
        for _, timer in self._waiting.values():
            timer.cancel()
        taken = [live for live, _ in self._waiting.values()]
        self._waiting.clear()
        return taken


class TabRunner:
    """Starts and stops processes, and turns their output into tab state."""

    def __init__(
        self,
        settings: Settings,
        loop: asyncio.AbstractEventLoop,
        sessions: SessionSource,
        events: RunnerEvents,
        models: Callable[[Settings], ModelsHealth] = local_models.check_settings,
    ) -> None:
        self._settings = settings
        self._loop = loop
        self._sessions = sessions
        self._events = events
        self._models = models
        self.live: dict[str, LiveTab] = {}
        self._late = LateEnds(loop)
        self.trees = ClaudeTreeFinder(settings.claude_home, loop, events.changed)
        self._finder = CodexSessionFinder(
            settings.codex_home,
            loop,
            lambda: {live.tab.session_id for live in self.live.values() if live.tab.session_id},
            events.changed,
        )
        self.quiet = QuietReader(
            settings, loop, self.is_open, self._take, lambda live: _keep(live, self._events)
        )

    def is_open(self, live: LiveTab) -> bool:
        """Whether `live` is still the tab's process: not closed, nor replaced."""
        return self.live.get(live.tab.id) is live

    def add(self, tab: Tab) -> LiveTab:
        """Prepare a tab, to be shown before its process is up, or with none while asleep."""
        holder: list[LiveTab] = []
        session = self._sessions.new(
            tab.id,
            lambda text: self.receive(holder[0], text),
            lambda code: to_loop(self._loop, self._exited, holder[0], code),
        )
        status = attention.ASLEEP if tab.asleep else attention.STARTING
        holder.append(LiveTab(tab=tab, session=session, status=status))
        self.live[tab.id] = holder[0]
        return holder[0]

    def adopt(self, tab: Tab, survivor: Survivor) -> LiveTab:
        """Take on a process the last window left running. What it reported while no
        window was reading is read now, so the tab is as it would have been."""
        holder: list[LiveTab] = []
        # The source hands over, inside `adopt` itself, what the process said after its
        # screen was read, and its exit if it died while away. Those come before there is
        # a tab to give them to, and after `unread` in time, so they wait for it.
        early: list[Callable[[LiveTab], None]] = []

        def on_output(text: str) -> None:
            if holder:
                self.receive(holder[0], text)
            else:
                early.append(lambda live: self.receive(live, text))

        def on_exit(code: int | None) -> None:
            if holder:
                to_loop(self._loop, self._exited, holder[0], code)
            else:
                early.append(lambda live: to_loop(self._loop, self._exited, live, code))

        session = self._sessions.adopt(survivor, on_output, on_exit)
        live = LiveTab(tab=tab, session=session)
        holder.append(live)
        restore_state(live, survivor.state)
        self.quiet.watch(live)
        for payload in live.scanner.feed(survivor.unread):
            self._apply(live, payload)
        self.live[tab.id] = live
        for event in early:
            event(live)
        return live

    def redraw(self, tab_id: str) -> None:
        """Have a process repaint its screen: a pseudo-console redraws on a resize, and a
        rebuilt terminal holds only as much as the host kept."""
        live = self.live.get(tab_id)
        if live is None or live.size == (0, 0):
            return
        rows, cols = live.size
        live.session.resize(rows, max(cols - 1, 1))
        self._loop.call_later(REDRAW_GAP_SECONDS, live.session.resize, rows, cols)

    def remember_all(self) -> None:
        """Leave every tab's state with its process, before the window goes."""
        for live in self.live.values():
            live.session.remember(state_of(live))

    async def start(self, tab: Tab, size: tuple[int, int], prompt: str | None = None) -> None:
        """Start the tab's process. A failure is shown in the tab rather than raised.
        `prompt` is sent to a resumed session as its next message."""
        live = self.live.get(tab.id)
        if live is None:
            return
        live.size = size
        await self._events.before_start(tab)
        if tab.agent == agents.LOCAL and not await wait_for_models(
            live, self._settings, self._models, self._events, self.is_open
        ):
            return
        if agents.app_cuts_worktree(tab):
            failed = await self._loop.run_in_executor(None, cut_worktree, live)
            if not self.is_open(live):
                # Closed during the cut: the close found no worktree yet to let go of.
                await self._loop.run_in_executor(None, release_worktrees, [tab])
                return
            if failed:
                self._events.output(tab.id, f"Could not make a worktree: {failed}\r\n")
                live.status = attention.EXITED
                self._events.changed()
                return
            self._events.changed()  # the tab's folder, which the page and the save show
        launch = await self._loop.run_in_executor(None, first_launch, self._settings, live, prompt)
        if not self.is_open(live):
            return
        if live.awaiting_trust:
            # The page drew the tab before this was known, and nothing else is bound to
            # tell it: the PR board's scan, which usually did, emits only what changed.
            self._events.changed()
        await self._run(live, launch)

    async def _run(self, live: LiveTab, launch: agents.Launch) -> None:
        tab = live.tab
        argv = agents.shell_argv(self._settings.shell, launch.argv)
        env = {**agents.agent_env(os.environ), **launch.env}
        live.started_at = time.time()
        if agents.speaks_claude(tab) and launch.env != agents.CLASSIC_RENDERER:
            # Before the start: its output can reach the loop while this awaits it.
            live.screen = ScreenWatch()
            live.booting_until = time.monotonic() + BOOTED_AFTER_LAUNCH_SECONDS
        self.quiet.watch(live)
        start = live.session.start
        try:
            await self._loop.run_in_executor(None, start, argv, launch.cwd, env, live.size)
        except SpawnError as exc:
            log.error("could not start tab %s: %s", tab.id, exc)
            self._events.output(tab.id, f"Could not start: {exc}\r\n")
            live.status = attention.EXITED
            self._events.changed()

    async def _reopen(self, live: LiveTab) -> None:
        """Replace a tab's process with its real start, now the folder is trusted. Whatever
        the agent says now is believed: asked again, a `claude -w` that still refuses would
        loop, and its own message is the better thing to leave on screen."""
        tab = live.tab
        await trust_saved(self._settings, tab)
        if not self.is_open(live):
            return  # closed during the wait
        fresh = self.add(tab)
        fresh.size = live.size
        fresh.backend = live.backend
        await self._loop.run_in_executor(None, live.session.close)
        if not self.is_open(fresh):
            return  # closed during the swap
        self._events.reset(tab.id)
        launch = await self._loop.run_in_executor(None, agents.launch_for, tab, self._settings)
        await self._run(fresh, launch)
        self._events.changed()

    def input(self, tab_id: str, data: str) -> None:
        """Send what the page typed. Raises `KeyError` for a tab that has gone."""
        live = self.live[tab_id]
        live.user_engaged = live.user_engaged or attention.is_user_input(data)
        live.drafting = attention.is_drafting(data, live.drafting)
        live.used_at = time.monotonic()
        if live.quiet is not None:
            live.quiet.on_input(data)
        live.session.write(data)

    async def close(self, tab_id: str) -> None:
        """End a tab's process, if it has one. A Claude still booting is left to finish
        first, out of sight, as ending it then would cost the next start its fullscreen."""
        live = self.live.pop(tab_id, None)
        if live is None:
            return
        self.quiet.stop(live)
        if not self._late.defer(live):
            await self._loop.run_in_executor(None, live.session.close)

    async def close_all(self) -> None:
        """End every process now, those of closed tabs left to boot too: nothing outlives
        the app to end them later."""
        ending = [*self.live.values()]
        for live in ending:
            self.quiet.stop(live)
        ending.extend(self._late.take_all())
        self.live.clear()
        await asyncio.gather(
            *(self._loop.run_in_executor(None, live.session.close) for live in ending)
        )

    async def find_unfound_sessions(self) -> None:
        """Last chance for a Codex tab that never reported a status after its first turn."""
        for live in self.live.values():
            if live.tab.agent == agents.CODEX and not live.tab.session_id:
                await self._finder.search(live.tab, live.started_at)

    def receive(self, live: LiveTab, text: str) -> None:
        """Take a chunk of output, on the reader thread or the loop. The session has
        already answered any status query in it."""
        payloads = live.scanner.feed(text)
        to_loop(self._loop, self._deliver, live, text, payloads)

    def _deliver(self, live: LiveTab, text: str, payloads: list[str]) -> None:
        if not self.is_open(live):
            return
        if live.screen is not None:
            live.screen.feed(text)
        self._events.output(live.tab.id, text)
        changed = any([self._apply(live, payload) for payload in payloads])
        changed = self.quiet.output(live) or changed
        if changed:
            _keep(live, self._events)

    def _take(self, live: LiveTab, state: str) -> bool:
        """Apply one state read from a quiet-watched tool, returning True if it changed."""
        before = _seen(live)
        self._take_state(live, state)
        return _settle(live, before)

    def _apply(self, live: LiveTab, payload: str) -> bool:
        """Take one OSC payload, returning True if the tab changed."""
        tab = live.tab
        before = _seen(live)
        state = reported_state(live, payload)
        if state is not None:
            unsettled = judge_screen(live, state)
            if unsettled is not None:
                self._loop.call_later(
                    SCREEN_SETTLES_SECONDS, note_screen, live, unsettled, self.is_open
                )
            self._take_state(live, state)
        title = attention.parse_title(payload)
        if title is not None:
            tab.title = attention.clean_title(title, tab.project) or tab.title
        return _settle(live, before)

    def _take_state(self, live: LiveTab, state: str) -> None:
        tab = live.tab
        live.used_at = time.monotonic()
        current = Presence(live.status, tab.attention, tab.parked)
        # Claude reports only `idle` as it starts, fresh or resumed (2.1.353), so its every
        # `working` is a turn: a restored tab's first, begun by a message, included.
        past_start = live.user_engaged or live.turned or agents.speaks_claude(tab)
        updated = attention.advance(current, state, past_start=past_start)
        note_untyped_turn(live, current, state, updated)
        note_dismissed_prompt(live, current, state, updated)
        live.turned = live.turned or attention.finishes_a_turn(current, state)
        live.status = updated.status
        tab.attention = updated.attention
        tab.parked = updated.parked
        if state == "clear" and live.quiet is not None:
            # The tool has gone and the shell is back.
            live.quiet = None
            self.quiet.stop(live)
        if live.awaiting_trust:
            self._past_trust(live, state)
        if tab.agent == agents.CODEX and not tab.session_id:
            self._finder.look_for(tab, live.started_at)
        if agents.speaks_claude(tab) and tab.worktree and not tab.cwd:
            self.trees.look_for(tab)

    def _past_trust(self, live: LiveTab, state: str) -> None:
        """The first state after the trust screen answers it: the shell's `clear` if it was
        declined, since the agent has gone, and anything else if it went on. The screen's
        own `clear` never gets here (`reported_state`), and `blocked` is the
        screen itself, which Claude Code 2.1.332 reports as
        `state=blocked:kind=permission:msg=<"trust this folder">` while it waits."""
        if state == attention.BLOCKED:
            return
        live.awaiting_trust = False
        # The screen's own `blocked` raised the flag, and the user has now answered it:
        # whatever state follows, the tab must not ask for input it has had.
        if live.tab.attention == attention.NEEDS_INPUT:
            live.tab.attention = attention.NO_ATTENTION
        if not live.worktree_after_trust:
            return
        live.worktree_after_trust = False
        if state == "clear":
            self._events.output(live.tab.id, DECLINED_NOTE)
        else:
            self._loop.create_task(self._reopen(live))

    def _exited(self, live: LiveTab, code: int | None) -> None:
        """A shell the user `exit`ed takes its tab with it, as in Windows Terminal. A
        failure stays open, so whatever it printed can still be read."""
        tab_id = live.tab.id
        if not self.is_open(live):
            return
        if code == 0:
            self._events.clean_exit(tab_id)
            return
        live.status = attention.EXITED
        self._events.changed()
