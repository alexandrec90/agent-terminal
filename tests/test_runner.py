import asyncio
import json
import time
from pathlib import Path
from typing import Any

from agent_terminal import agents
from agent_terminal.attention import BLOCKED, EXITED, IDLE, NEEDS_INPUT, WORKING
from agent_terminal.pty_session import PtyProcess, SpawnError
from agent_terminal.runner import (
    ClaudeTreeFinder,
    LiveTab,
    RunnerEvents,
    TabRunner,
    restore_state,
    state_of,
)
from agent_terminal.sessions import LocalSessions, Survivor
from agent_terminal.settings import Settings
from agent_terminal.store import Tab


class Process:
    pid: int | None = 1
    exitstatus: int | None = 0

    def __init__(self) -> None:
        self.written: list[str] = []

    def read(self, _size: int) -> str:
        raise EOFError

    def write(self, text: str) -> None:
        self.written.append(text)

    def setwinsize(self, rows: int, cols: int) -> None: ...

    def isalive(self) -> bool:
        return False


def make_tab(tmp_path: Path, agent: str = "claude") -> Tab:
    return Tab(id="t", project="demo", project_path=str(tmp_path), agent=agent, created_at=0.0)


class Rig:
    def __init__(self, tmp_path: Path, loop: asyncio.AbstractEventLoop) -> None:
        self.outputs: list[tuple[str, str]] = []
        self.changes: list[bool] = []
        self.clean: list[str] = []
        self.resets: list[str] = []
        self.process = Process()
        self.runner = TabRunner(
            Settings(
                data_dir=tmp_path,
                claude_home=tmp_path,
                claude_config_file=tmp_path / "claude.json",
                codex_home=tmp_path,
            ),
            loop,
            LocalSessions(self.spawn),
            RunnerEvents(
                lambda tab_id, text: self.outputs.append((tab_id, text)),
                lambda: self.changes.append(True),
                self.clean.append,
                self.resets.append,
            ),
        )

    def spawn(self, *_: Any) -> PtyProcess:
        return self.process


def run(tmp_path: Path, body) -> None:
    async def go() -> None:
        await body(Rig(tmp_path, asyncio.get_running_loop()))

    asyncio.run(go())


def test_add_shows_a_tab_before_its_process_exists(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        live = rig.runner.add(tab)
        assert isinstance(live, LiveTab)
        assert rig.runner.live[tab.id].status == "starting"

    run(tmp_path, body)


def test_typing_is_use_and_leaves_a_draft_until_sent(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        live.used_at = 0.0
        rig.runner.input("t", "h")
        assert live.drafting
        assert live.used_at > 0
        rig.runner.input("t", "\r")
        assert not live.drafting

    run(tmp_path, body)


def test_a_reported_status_is_use(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        live.used_at = 0.0
        rig.runner.receive(live, "\x1b]7501;state=idle\x1b\\")
        await asyncio.sleep(0)
        assert live.used_at > 0

    run(tmp_path, body)


def test_receive_leaves_the_query_to_the_session(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        await rig.runner.start(live.tab, (24, 80))
        await asyncio.sleep(0)
        await asyncio.to_thread(rig.runner.receive, live, "\x1b]7501;?\x1b\\")
        assert rig.process.written == []

    run(tmp_path, body)


class Remembering:
    """A session that only records what it is told."""

    def __init__(self) -> None:
        self.remembered: list[dict[str, Any]] = []
        self.sizes: list[tuple[int, int]] = []

    def start(self, *_: Any) -> None: ...
    def write(self, text: str) -> None: ...
    def close(self) -> None: ...

    def resize(self, rows: int, cols: int) -> None:
        self.sizes.append((rows, cols))

    def remember(self, state: dict[str, Any]) -> None:
        self.remembered.append(state)


class Adopting(LocalSessions):
    """Hands back `Remembering` sessions for survivors."""

    def __init__(self) -> None:
        super().__init__()
        self.adopted: list[Survivor] = []
        self.session = Remembering()
        self.callbacks: list[Any] = []

    def adopt(self, survivor, on_output, on_exit):
        self.adopted.append(survivor)
        self.callbacks.append((on_output, on_exit))
        return self.session


def test_adopt_carries_on_from_what_was_remembered(tmp_path):
    async def body(rig: Rig) -> None:
        source = Adopting()
        rig.runner._sessions = source
        state = {"status": WORKING, "user_engaged": True, "started_at": 5.0, "rows": 20}
        survivor = Survivor(
            tab_id="t",
            key="k",
            alive=True,
            state=state,
            screen="old\x1b]7501;state=working\x1b\\new\x1b]7501;state=blocked\x1b\\",
            unread="new\x1b]7501;state=blocked\x1b\\",
        )
        tab = make_tab(tmp_path)
        live = rig.runner.adopt(tab, survivor)
        assert rig.runner.live["t"] is live
        assert live.session is source.session
        assert live.started_at == 5.0
        assert live.user_engaged is True
        # Only what it had not read yet is read again: it was blocked while away.
        assert live.status == BLOCKED
        assert tab.attention == NEEDS_INPUT
        assert source.adopted == [survivor]

    run(tmp_path, body)


def test_output_after_adoption_reaches_the_tab(tmp_path):
    async def body(rig: Rig) -> None:
        source = Adopting()
        rig.runner._sessions = source
        rig.runner.adopt(make_tab(tmp_path), Survivor(tab_id="t", key="k", alive=True))
        on_output, on_exit = source.callbacks[0]
        on_output("\x1b]7501;state=done\x1b\\")
        await asyncio.sleep(0.01)
        assert rig.outputs == [("t", "\x1b]7501;state=done\x1b\\")]
        assert rig.runner.live["t"].status == IDLE
        on_exit(1)
        await asyncio.sleep(0.01)
        assert rig.runner.live["t"].status == EXITED

    run(tmp_path, body)


class Replaying(Adopting):
    """Hands over, inside `adopt`, what the process did after its screen was read: as
    `HostSessions` does with the events the host sent before anyone listened."""

    def __init__(self, output: str = "", exit_code: int | None = None) -> None:
        super().__init__()
        self.output = output
        self.exit_code = exit_code

    def adopt(self, survivor, on_output, on_exit):
        session = super().adopt(survivor, on_output, on_exit)
        if self.output:
            on_output(self.output)
        if self.exit_code is not None:
            on_exit(self.exit_code)
        return session


def test_output_handed_over_during_adoption_reaches_the_tab(tmp_path):
    # Regression: this raised IndexError in `_restore`, and the window came up empty.
    async def body(rig: Rig) -> None:
        rig.runner._sessions = Replaying(output="later\x1b]7501;state=done\x1b\\")
        survivor = Survivor(
            tab_id="t",
            key="k",
            alive=True,
            screen="old\x1b]7501;state=working\x1b\\",
            unread="\x1b]7501;state=working\x1b\\",
        )
        live = rig.runner.adopt(make_tab(tmp_path), survivor)
        assert rig.runner.live["t"] is live
        await asyncio.sleep(0.01)
        assert rig.outputs == [("t", "later\x1b]7501;state=done\x1b\\")]
        # The handed-over output is newer than `unread`, so it has the last word.
        assert live.status == IDLE

    run(tmp_path, body)


def test_an_exit_handed_over_during_adoption_reaches_the_tab(tmp_path):
    async def body(rig: Rig) -> None:
        rig.runner._sessions = Replaying(exit_code=4)
        live = rig.runner.adopt(make_tab(tmp_path), Survivor(tab_id="t", key="k", alive=False))
        await asyncio.sleep(0.01)
        assert live.status == EXITED

    run(tmp_path, body)


def test_a_change_is_remembered_with_the_process(tmp_path):
    async def body(rig: Rig) -> None:
        source = Adopting()
        rig.runner._sessions = source
        live = rig.runner.adopt(make_tab(tmp_path), Survivor(tab_id="t", key="k", alive=True))
        rig.runner.receive(live, "\x1b]7501;state=working\x1b\\")
        await asyncio.sleep(0.01)
        assert source.session.remembered[-1]["status"] == WORKING

    run(tmp_path, body)


def test_state_of_is_what_restore_reads(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        live.status = WORKING
        live.user_engaged = True
        live.awaiting_trust = True
        live.drafting = True
        live.size = (30, 90)
        state = state_of(live)
        again = rig.runner.add(make_tab(tmp_path))
        restore_state(again, state)
        assert state_of(again) == state
        restore_state(again, {})
        assert again.status == "starting"
        assert again.size == (0, 0)

    run(tmp_path, body)


def test_remember_all_tells_every_session(tmp_path):
    async def body(rig: Rig) -> None:
        source = Adopting()
        rig.runner._sessions = source
        rig.runner.adopt(make_tab(tmp_path), Survivor(tab_id="t", key="k", alive=True))
        rig.runner.remember_all()
        assert source.session.remembered[-1]["status"] == "starting"

    run(tmp_path, body)


def test_redraw_resizes_away_and_back(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_terminal.runner.REDRAW_GAP_SECONDS", 0)

    async def body(rig: Rig) -> None:
        source = Adopting()
        rig.runner._sessions = source
        live = rig.runner.adopt(make_tab(tmp_path), Survivor(tab_id="t", key="k", alive=True))
        rig.runner.redraw("t")
        assert source.session.sizes == []  # no size known yet
        live.size = (30, 100)
        rig.runner.redraw("t")
        rig.runner.redraw("gone")
        await asyncio.sleep(0.01)
        assert source.session.sizes == [(30, 99), (30, 100)]

    run(tmp_path, body)


def test_a_status_change_is_announced_once(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner.receive(live, "\x1b]7501;state=working:app=x\x1b\\")
        rig.runner.receive(live, "\x1b]7501;state=working:app=x:msg=YQ==\x1b\\")
        await asyncio.sleep(0.01)
        assert live.status == WORKING
        assert rig.changes == [True]

    run(tmp_path, body)


def test_a_change_the_user_set_going_stamps_the_tab(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_terminal.runner.time.time", lambda: 1234.0)

    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner.input("t", "fix it\r")
        rig.runner.receive(live, "\x1b]7501;state=working:app=x\x1b\\")
        await asyncio.sleep(0.01)
        assert live.tab.updated_at == 1234.0

    run(tmp_path, body)


def test_a_change_before_the_user_types_leaves_the_stamp(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        # A restored session settling, or Codex's `working` on every start.
        rig.runner.receive(live, "\x1b]7501;state=working:app=x\x1b\\")
        rig.runner.receive(live, "\x1b]7501;state=idle:app=x\x1b\\")
        await asyncio.sleep(0.01)
        assert live.tab.updated_at is None

    run(tmp_path, body)


def test_a_repeated_state_leaves_the_stamp(tmp_path, monkeypatch):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner.input("t", "x")
        rig.runner.receive(live, "\x1b]7501;state=working:app=x\x1b\\")
        await asyncio.sleep(0.01)
        monkeypatch.setattr("agent_terminal.runner.time.time", lambda: 9999.0)
        rig.runner.receive(live, "\x1b]7501;state=working:app=x\x1b\\")
        await asyncio.sleep(0.01)
        assert live.tab.updated_at != 9999.0

    run(tmp_path, body)


def test_output_from_a_closed_tab_changes_nothing(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        await rig.runner.close("t")
        rig.runner.receive(live, "\x1b]7501;state=working\x1b\\")
        await asyncio.sleep(0.01)
        assert rig.changes == []

    run(tmp_path, body)


def test_a_spawn_failure_reaches_the_tab(tmp_path):
    def refuse(*_: Any) -> PtyProcess:
        raise SpawnError("no such shell")

    async def body(rig: Rig) -> None:
        rig.runner._sessions = LocalSessions(refuse)
        tab = make_tab(tmp_path)
        live = rig.runner.add(tab)
        await rig.runner.start(tab, (24, 80))
        assert live.status == EXITED
        assert "no such shell" in rig.outputs[0][1]

    run(tmp_path, body)


def test_a_clean_exit_is_handed_up_and_a_failure_stays(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner._exited(live, 0)
        assert rig.clean == ["t"]
        rig.runner._exited(live, 1)
        assert live.status == EXITED

    run(tmp_path, body)


def test_an_exit_from_a_process_since_replaced_is_ignored(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        replaced = rig.runner.add(tab)
        rig.runner.add(tab)
        rig.runner._exited(replaced, 0)
        assert rig.clean == []

    run(tmp_path, body)


def test_output_from_a_process_since_replaced_is_dropped(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        replaced = rig.runner.add(tab)
        rig.runner.add(tab)
        rig.runner.receive(replaced, "old screen")
        await asyncio.sleep(0.01)
        assert rig.outputs == []

    run(tmp_path, body)


def test_closing_during_the_swap_starts_nothing(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        tab.worktree = True
        live = rig.runner.add(tab)
        reopening = asyncio.create_task(rig.runner._reopen(live))
        await asyncio.sleep(0)
        await rig.runner.close("t")
        await reopening
        assert rig.resets == []

    run(tmp_path, body)


def test_starting_a_closed_tab_does_nothing(tmp_path):
    async def body(rig: Rig) -> None:
        await rig.runner.start(make_tab(tmp_path), (24, 80))
        assert rig.outputs == []

    run(tmp_path, body)


def test_close_all_empties_the_table(tmp_path):
    async def body(rig: Rig) -> None:
        rig.runner.add(make_tab(tmp_path))
        await rig.runner.close_all()
        assert rig.runner.live == {}

    run(tmp_path, body)


class Ending(Remembering):
    """A session that records each time it is ended."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def booting(rig: Rig, tmp_path: Path, seconds: float) -> Ending:
    """A tab whose Claude is `seconds` short of having booted."""
    live = rig.runner.add(make_tab(tmp_path))
    live.session = session = Ending()
    live.booting_until = time.monotonic() + seconds
    return session


def test_a_closed_tab_s_claude_still_booting_is_ended_once_booted(tmp_path):
    """The bug: Claude Code 2.1.352 counts a fullscreen launch ended in its first seconds
    as a crash of the renderer, and starts the machine's next Claude classic. Waking a tab
    asleep and closing it at a glance did exactly that."""

    async def body(rig: Rig) -> None:
        session = booting(rig, tmp_path, 0.05)
        await rig.runner.close("t")
        assert "t" not in rig.runner.live
        assert session.closed == 0
        await settle(lambda: session.closed == 1)
        assert session.closed == 1

    run(tmp_path, body)


def test_a_closed_tab_s_booted_claude_is_ended_at_once(tmp_path):
    async def body(rig: Rig) -> None:
        session = booting(rig, tmp_path, -1.0)
        await rig.runner.close("t")
        assert session.closed == 1

    run(tmp_path, body)


def test_close_all_ends_a_booting_claude_at_once_and_once_only(tmp_path):
    async def body(rig: Rig) -> None:
        waiting = booting(rig, tmp_path, 0.05)
        await rig.runner.close("t")
        open_one = booting(rig, tmp_path, 60.0)
        await rig.runner.close_all()
        assert (waiting.closed, open_one.closed) == (1, 1)
        assert rig.runner.live == {}
        await asyncio.sleep(0.1)
        assert waiting.closed == 1

    run(tmp_path, body)


def test_a_claude_start_boots_until_shortly_after_its_first_report(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_terminal.runner.BOOTED_AFTER_LAUNCH_SECONDS", 30.0)
    monkeypatch.setattr("agent_terminal.runner.BOOTED_AFTER_REPORT_SECONDS", 12.0)

    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        live = rig.runner.add(tab)
        before = time.monotonic()
        await rig.runner.start(tab, (24, 80))
        assert live.booting_until is not None
        assert before + 30.0 <= live.booting_until <= time.monotonic() + 30.0
        rig.runner.receive(live, "\x1b]7501;state=idle\x1b\\")
        await asyncio.sleep(0.01)
        assert live.booting_until <= time.monotonic() + 12.0

    run(tmp_path, body)


def test_codex_and_the_trust_screen_s_claude_are_never_waited_for(tmp_path):
    async def body(rig: Rig) -> None:
        codex = make_tab(tmp_path, agent="codex")
        live = rig.runner.add(codex)
        await rig.runner.start(codex, (24, 80))
        assert live.booting_until is None
        tab = make_tab(tmp_path)
        asking = rig.runner.add(tab)
        launch = agents.claude_trust_launch(tab, rig.runner._settings)
        await rig.runner._run(asking, launch)
        assert asking.booting_until is None

    run(tmp_path, body)


def write_transcript(tmp_path: Path, session_id: str, tree: str) -> None:
    """Claude's transcript as `claude -w` begins it; the rig's Claude home is `tmp_path`."""
    directory = tmp_path / "projects" / "C--encoded"
    directory.mkdir(parents=True, exist_ok=True)
    record = {"type": "worktree-state", "worktreeSession": {"worktreePath": tree}}
    (directory / f"{session_id}.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")


def claude_worktree_tab(tmp_path: Path) -> Tab:
    tab = make_tab(tmp_path)
    tab.worktree = True
    tab.session_id = "s-1"
    return tab


def test_the_worktree_claude_named_is_recorded_once_it_says_so(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(claude_worktree_tab(tmp_path))
        write_transcript(tmp_path, "s-1", "C:\\repo\\.claude\\worktrees\\calm-otter")
        rig.runner.receive(live, "\x1b]7501;state=working\x1b\\")
        await settle(lambda: live.tab.cwd is not None)
        assert live.tab.cwd == "C:\\repo\\.claude\\worktrees\\calm-otter"
        assert len(rig.changes) == 2  # the status, then the folder

    run(tmp_path, body)


def test_a_tree_not_yet_written_is_looked_for_again(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(claude_worktree_tab(tmp_path))
        rig.runner.receive(live, "\x1b]7501;state=working\x1b\\")
        await settle(lambda: rig.runner.live["t"].status == "working")
        await settle(lambda: not rig.runner.trees._finding)
        assert live.tab.cwd is None
        write_transcript(tmp_path, "s-1", "C:\\tree")
        rig.runner.receive(live, "\x1b]7501;state=idle\x1b\\")
        await settle(lambda: live.tab.cwd is not None)
        assert live.tab.cwd == "C:\\tree"

    run(tmp_path, body)


def test_a_tab_with_a_known_folder_or_no_worktree_is_not_searched(tmp_path):
    async def body(rig: Rig) -> None:
        known = claude_worktree_tab(tmp_path)
        known.cwd = "C:\\known"
        plain = make_tab(tmp_path)
        plain.id, plain.session_id = "p", "s-2"
        write_transcript(tmp_path, "s-1", "C:\\other")
        write_transcript(tmp_path, "s-2", "C:\\other")
        for tab in (known, plain):
            rig.runner.receive(rig.runner.add(tab), "\x1b]7501;state=working\x1b\\")
        await asyncio.sleep(0.05)
        assert (known.cwd, plain.cwd) == ("C:\\known", None)

    run(tmp_path, body)


def test_one_search_at_a_time_per_tab(tmp_path):
    async def body(rig: Rig) -> None:
        tab = claude_worktree_tab(tmp_path)
        rig.runner.trees._finding.add(tab.id)
        rig.runner.trees.look_for(tab)
        await asyncio.sleep(0.01)
        assert rig.runner.trees._finding == {tab.id}  # the running search still owns it

    run(tmp_path, body)


def test_a_search_records_the_tree_and_reports_the_change(tmp_path):
    async def body() -> None:
        changes: list[bool] = []
        tab = claude_worktree_tab(tmp_path)
        finder = ClaudeTreeFinder(
            tmp_path, asyncio.get_running_loop(), lambda: changes.append(True)
        )
        await finder.search(tab, "s-1")
        assert (tab.cwd, changes) == (None, [])
        write_transcript(tmp_path, "s-1", "C:\\tree")
        await finder.search(tab, "s-1")
        assert (tab.cwd, changes) == ("C:\\tree", [True])

    asyncio.run(body())


def test_a_tab_without_a_session_is_not_searched(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        tab.worktree = True
        rig.runner.trees.look_for(tab)
        assert rig.runner.trees._finding == set()

    run(tmp_path, body)


async def settle(condition) -> None:
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)


def test_find_unfound_sessions_skips_tabs_that_know_theirs(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path, agent="codex")
        tab.session_id = "known"
        rig.runner.add(tab)
        await rig.runner.find_unfound_sessions()
        assert tab.session_id == "known"

    run(tmp_path, body)
