import asyncio
import base64
import json
import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from agent_terminal import agents
from agent_terminal import runner as runner_module
from agent_terminal.attention import (
    BLOCKED,
    EXITED,
    FINISHED,
    IDLE,
    NEEDS_INPUT,
    NO_MODELS,
    SHELL,
    SHELL_RETURNED,
    WORKING,
    Presence,
)
from agent_terminal.local_models import ModelsHealth
from agent_terminal.pty_session import PtyProcess, SpawnError
from agent_terminal.runner import (
    ClaudeTreeFinder,
    LateEnds,
    LiveTab,
    RunnerEvents,
    ScreenWatch,
    TabRunner,
    first_launch,
    judge_screen,
    note_dismissed_prompt,
    note_screen,
    note_untyped_turn,
    nothing_first,
    reported_state,
    restore_state,
    state_of,
    to_loop,
    trust_saved,
)
from agent_terminal.runner_local import QuietReader, wait_for_models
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


def test_judge_screen_logs_the_renderer_once_past_the_trust_screen(tmp_path, caplog):
    live = LiveTab(tab=make_tab(tmp_path), session=None)
    watch = ScreenWatch()
    watch.feed("\x1b[?1049h")
    live.screen = watch
    caplog.set_level("INFO", logger="agent_terminal.runner")
    judge_screen(live, BLOCKED)
    judge_screen(live, "clear")
    assert live.screen is watch
    judge_screen(live, IDLE)
    assert live.screen is None
    assert "settled on the fullscreen screen" in caplog.text
    caplog.clear()
    judge_screen(live, WORKING)
    assert caplog.text == ""


def test_judge_screen_calls_a_start_without_the_alternate_screen_classic(tmp_path, caplog):
    live = LiveTab(tab=make_tab(tmp_path), session=None)
    live.screen = ScreenWatch()
    caplog.set_level("INFO", logger="agent_terminal.runner")
    due = judge_screen(live, IDLE)
    assert due is live.screen and caplog.text == ""
    # A later report does not ask for a second look.
    assert judge_screen(live, WORKING) is None
    note_screen(live, due)
    assert "settled on the classic screen" in caplog.text
    assert live.screen is None


def test_a_screen_entered_just_after_the_first_report_is_fullscreen(tmp_path, caplog):
    """Claude Code 2.1.358 in the home folder, which asks for trust at every start: `idle`
    came 30 ms before the alternate screen, and all 21 such starts were logged classic."""
    live = LiveTab(tab=make_tab(tmp_path), session=None)
    live.screen = ScreenWatch()
    caplog.set_level("INFO", logger="agent_terminal.runner")
    for state in (BLOCKED, "clear"):
        assert judge_screen(live, state) is None
    due = judge_screen(live, IDLE)
    assert due is not None
    due.feed("\x1b[?1049h")
    note_screen(live, due)
    assert "settled on the fullscreen screen" in caplog.text


def test_a_start_over_before_its_screen_settled_is_not_judged(tmp_path, caplog):
    live = LiveTab(tab=make_tab(tmp_path), session=None)
    live.screen = ScreenWatch()
    caplog.set_level("INFO", logger="agent_terminal.runner")
    due = judge_screen(live, IDLE)
    judge_screen(live, "clear")
    assert due is not None and live.screen is None
    note_screen(live, due)
    assert caplog.text == ""


def test_the_runner_looks_again_once_the_screen_has_settled(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(runner_module, "SCREEN_SETTLES_SECONDS", 0.01)
    caplog.set_level("INFO", logger="agent_terminal.runner")

    async def body(rig: Rig) -> None:
        kept = rig.runner.add(make_tab(tmp_path))
        kept.screen = ScreenWatch()
        rig.runner._deliver(kept, "", ["7501;state=idle:app=claude-code"])
        rig.runner._deliver(kept, "\x1b[?1049h", [])
        gone = rig.runner.add(replace(make_tab(tmp_path), id="closed"))
        gone.screen = ScreenWatch()
        rig.runner._deliver(gone, "", ["7501;state=idle:app=claude-code"])
        del rig.runner.live["closed"]
        await asyncio.sleep(0.1)

    run(tmp_path, body)
    said = [m for m in caplog.messages if "settled on" in m]
    assert said == ["claude tab t settled on the fullscreen screen"]


def test_to_loop_runs_the_callback_on_the_loop():
    seen: list[int] = []

    async def go() -> None:
        to_loop(asyncio.get_running_loop(), seen.append, 7)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert seen == [7]


def test_to_loop_drops_the_callback_once_the_loop_has_closed():
    loop = asyncio.new_event_loop()
    loop.close()
    seen: list[int] = []
    to_loop(loop, seen.append, 7)
    assert seen == []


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


def osc_states(*bodies: str) -> str:
    return "".join(f"\x1b]7501;{body}\x1b\\" for body in bodies)


def test_a_turn_nobody_typed_is_working_not_finished(tmp_path):
    # Regression: a tab launched with its prompt and never typed in kept "finished" while
    # a scheduled prompt had it working again. Captured from Claude Code 2.1.353.
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner.receive(live, osc_states("state=working:app=claude-code"))
        rig.runner.receive(live, osc_states("state=done:app=claude-code"))
        await asyncio.sleep(0.01)
        assert live.tab.attention == FINISHED
        rig.runner.receive(live, osc_states("state=working:app=claude-code"))
        await asyncio.sleep(0.01)
        assert (live.status, live.tab.attention) == (WORKING, "")

    run(tmp_path, body)


def test_a_restored_claude_tabs_first_untyped_turn_is_working(tmp_path, caplog):
    # Regression (QA of #155): a tab restored flagged "finished", its Claude resumed and
    # never typed in, kept "finished" through a turn a message from another session began.
    # Claude reports only `idle` as it starts, fresh or resumed, so its first `working` is
    # a turn. Captured from Claude Code 2.1.353 `--resume`.
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        tab.attention = FINISHED
        live = rig.runner.add(tab)
        rig.runner.receive(live, osc_states("state=idle:app=claude-code"))
        await asyncio.sleep(0.01)
        assert (live.status, tab.attention) == (IDLE, FINISHED)
        with caplog.at_level(logging.INFO, logger="agent_terminal.runner"):
            rig.runner.receive(live, osc_states("state=working:app=claude-code"))
            await asyncio.sleep(0.01)
        assert (live.status, tab.attention) == (WORKING, "")
        assert (
            f"claude tab {tab.id} began a turn nobody typed while flagged finished, and shows working"
            in caplog.text
        )

    run(tmp_path, body)


def test_a_typed_turn_or_an_unflagged_tab_logs_no_untyped_turn(tmp_path, caplog):
    async def body(rig: Rig) -> None:
        typed = make_tab(tmp_path)
        typed.attention = FINISHED
        live = rig.runner.add(typed)
        unflagged = rig.runner.add(
            Tab(id="u", project="demo", project_path=str(tmp_path), agent="claude", created_at=0.0)
        )
        with caplog.at_level(logging.INFO, logger="agent_terminal.runner"):
            rig.runner.input(typed.id, "go\r")
            rig.runner.receive(live, osc_states("state=working:app=claude-code"))
            rig.runner.receive(unflagged, osc_states("state=working:app=claude-code"))
            await asyncio.sleep(0.01)
        assert "nobody typed" not in caplog.text

    run(tmp_path, body)


def test_note_untyped_turn_is_about_claude_tabs_alone(tmp_path, caplog):
    flagged = Presence(IDLE, FINISHED, False)
    after = Presence(WORKING, "", False)
    with caplog.at_level(logging.INFO, logger="agent_terminal.runner"):
        codex = LiveTab(tab=make_tab(tmp_path, agents.CODEX), session=None)
        claude = LiveTab(tab=make_tab(tmp_path), session=None)
        note_untyped_turn(codex, flagged, WORKING, after)
        note_untyped_turn(claude, flagged, "done", after)
        assert caplog.text == ""
        note_untyped_turn(claude, flagged, WORKING, Presence(WORKING, FINISHED, False))
    assert caplog.text.rstrip().endswith("while flagged finished, and shows finished")


def test_a_question_dismissed_with_escape_stops_asking(tmp_path, caplog):
    # Claude Code 2.1.353, captured: Escape on a question reports `blocked`, then `idle`.
    question = "state=blocked:app=claude-code:kind=question:msg=YW5zd2Vy"

    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        live = rig.runner.add(tab)
        rig.runner.receive(live, osc_states("state=working:app=claude-code", question))
        await asyncio.sleep(0.01)
        assert (live.status, tab.attention) == (BLOCKED, NEEDS_INPUT)
        with caplog.at_level(logging.INFO, logger="agent_terminal.runner"):
            rig.runner.input(tab.id, "\x1b")
            rig.runner.receive(live, osc_states("state=idle:app=claude-code"))
            await asyncio.sleep(0.01)
        assert (live.status, tab.attention) == (IDLE, "")
        assert f"tab {tab.id} left a prompt unanswered, and shows idle" in caplog.text

    run(tmp_path, body)


def test_note_dismissed_prompt_skips_the_trust_screen_and_other_moves(tmp_path, caplog):
    blocked = Presence(BLOCKED, NEEDS_INPUT, False)
    after = Presence(IDLE, "", False)
    with caplog.at_level(logging.INFO, logger="agent_terminal.runner"):
        live = LiveTab(tab=make_tab(tmp_path), session=None)
        note_dismissed_prompt(live, Presence(WORKING, "", False), IDLE, after)
        note_dismissed_prompt(live, blocked, "done", after)
        live.awaiting_trust = True
        note_dismissed_prompt(live, blocked, IDLE, after)
        assert caplog.text == ""
        live.awaiting_trust = False
        note_dismissed_prompt(live, blocked, IDLE, Presence(IDLE, NEEDS_INPUT, False))
    assert caplog.text.rstrip().endswith("left a prompt unanswered, and shows input")


def test_a_start_keeps_a_restored_tabs_flag(tmp_path):
    # Codex reports idle, working, idle on every start, a resumed one included.
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path, agents.CODEX)
        tab.attention = FINISHED
        live = rig.runner.add(tab)
        rig.runner.receive(live, osc_states("state=idle", "state=working", "state=idle"))
        await asyncio.sleep(0.01)
        assert (live.status, tab.attention) == (IDLE, FINISHED)

    run(tmp_path, body)


def test_a_turn_with_a_background_task_finishes(tmp_path):
    # Regression: the task's `clear:id=` read as Claude leaving, so the tab went to the
    # shell and its `done` raised no flag. Captured from Claude Code 2.1.353.
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        rig.runner.input("t", "go\r")
        rig.runner.receive(
            live,
            osc_states(
                "state=working:app=claude-code",
                "state=working:app=claude-code:id=bg9b0yx3m:title=U2xlZXA=",
                "state=working:app=claude-code:msg=MSBzaGVsbCBzdGlsbCBydW5uaW5n",
                "state=working:app=claude-code",
                "state=clear:id=bg9b0yx3m",
            ),
        )
        await asyncio.sleep(0.01)
        assert live.status == WORKING
        rig.runner.receive(live, osc_states("state=done:app=claude-code"))
        await asyncio.sleep(0.01)
        assert (live.status, live.tab.attention) == (IDLE, FINISHED)

    run(tmp_path, body)


def test_state_of_is_what_restore_reads(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        live.status = WORKING
        live.user_engaged = True
        live.turned = True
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


class SlowToClose(Remembering):
    """A session whose close waits to be let go, which holds a swap open: Python 3.14
    does not yield for an executor call that is already done."""

    def __init__(self) -> None:
        super().__init__()
        self.let_go = threading.Event()

    def close(self) -> None:
        assert self.let_go.wait(10)


def test_closing_during_the_swap_starts_nothing(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path)
        tab.worktree = True
        live = rig.runner.add(tab)
        live.session = old = SlowToClose()
        entries = {tmp_path.as_posix(): {"hasTrustDialogAccepted": True}}
        (tmp_path / "claude.json").write_text(json.dumps({"projects": entries}))
        reopening = asyncio.create_task(rig.runner._reopen(live))
        # The trust record is read first; the swap has begun once the tab has a new session.
        await settle(lambda: rig.runner.live["t"] is not live)
        assert rig.runner.live["t"] is not live
        await rig.runner.close("t")
        old.let_go.set()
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


def test_late_ends_does_nothing_for_a_booted_claude(tmp_path):
    async def body(rig: Rig) -> None:
        session = Ending()
        live = LiveTab(tab=make_tab(tmp_path), session=session)
        late = LateEnds(asyncio.get_running_loop())
        assert late.defer(live) is False
        assert late.take_all() == []
        assert session.closed == 0

    run(tmp_path, body)


def test_late_ends_ends_a_booting_claude_once_booted(tmp_path):
    async def body(rig: Rig) -> None:
        session = Ending()
        live = LiveTab(tab=make_tab(tmp_path), session=session)
        live.booting_until = time.monotonic() + 0.05
        late = LateEnds(asyncio.get_running_loop())
        assert late.defer(live) is True
        assert session.closed == 0
        await settle(lambda: session.closed == 1)
        assert session.closed == 1
        assert late.take_all() == []

    run(tmp_path, body)


def test_late_ends_take_all_hands_over_the_waiting_and_cancels_their_timers(tmp_path):
    async def body(rig: Rig) -> None:
        session = Ending()
        live = LiveTab(tab=make_tab(tmp_path), session=session)
        live.booting_until = time.monotonic() + 0.05
        late = LateEnds(asyncio.get_running_loop())
        late.defer(live)
        assert late.take_all() == [live]
        assert late.take_all() == []
        await asyncio.sleep(0.1)
        assert session.closed == 0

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


class Models:
    """Stands in for the router: answers from `answers` in turn, the last one for good."""

    def __init__(self, *answers: ModelsHealth) -> None:
        self.answers = list(answers)
        self.asked = 0

    def __call__(self, _settings: Settings) -> ModelsHealth:
        self.asked += 1
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


DOWN = ModelsHealth(False, problem="Every 'chat' backend is down.", tried=("main: off",))
UP = ModelsHealth(True, backend="main")


def local_rig(rig: Rig, models: Models) -> list[tuple[Any, ...]]:
    """Point the rig at stand-in models, and record each start's arguments."""
    spawned: list[tuple[Any, ...]] = []

    def spawn(*args: Any) -> PtyProcess:
        spawned.append(args)
        return rig.process

    rig.runner._models = models
    rig.runner._sessions = LocalSessions(spawn)
    rig.runner._settings.local_retry_seconds = 0.01
    rig.runner._settings.local_clients_dir = Path("C:/clients")
    return spawned


def command_of(spawned: tuple[Any, ...]) -> str:
    return base64.b64decode(spawned[0][-1]).decode("utf-16-le")


def local_tab(tmp_path: Path, client: str = "claude") -> Tab:
    tab = make_tab(tmp_path, agent="local")
    tab.local_client = client
    tab.session_id = "s-1" if client == "claude" else None
    return tab


def test_a_local_tab_starts_once_its_models_answer(tmp_path):
    async def body(rig: Rig) -> None:
        spawned = local_rig(rig, Models(UP))
        live = rig.runner.add(local_tab(tmp_path))
        await rig.runner.start(live.tab, (24, 80))
        assert live.backend == "main"
        assert rig.outputs[0] == ("t", "Local models: 'chat' is answered by main.\r\n")
        assert "'claude' '--settings'" in command_of(spawned[0])

    run(tmp_path, body)


def test_a_start_takes_up_what_another_pc_did_first(tmp_path):
    async def body(rig: Rig) -> None:
        order: list[str] = []

        async def before_start(tab: Tab) -> None:
            await nothing_first(tab)
            order.append(f"taken up {tab.id}")

        def spawn(*_: Any) -> PtyProcess:
            order.append("started")
            return rig.process

        rig.runner._events = replace(rig.runner._events, before_start=before_start)
        rig.runner._sessions = LocalSessions(spawn)
        tab = make_tab(tmp_path)
        rig.runner.add(tab)
        await rig.runner.start(tab, (24, 80))
        assert order == ["taken up t", "started"]

    run(tmp_path, body)


def test_a_local_tab_whose_models_are_down_says_so_and_waits(tmp_path):
    async def body(rig: Rig) -> None:
        models = Models(DOWN, DOWN, DOWN, UP)
        spawned = local_rig(rig, models)
        live = rig.runner.add(local_tab(tmp_path, "aider"))
        statuses: list[str] = []
        rig.runner._events = RunnerEvents(
            lambda tab_id, text: rig.outputs.append((tab_id, text)),
            lambda: statuses.append(live.status),
            rig.clean.append,
            rig.resets.append,
        )
        await rig.runner.start(live.tab, (24, 80))
        said = [text for _, text in rig.outputs if "unavailable" in text]
        # Said once, not at every ask.
        assert len(said) == 1
        assert "Every 'chat' backend is down." in said[0]
        assert "main: off" in said[0]
        assert models.asked == 4
        assert statuses[0] == NO_MODELS
        assert len(spawned) == 1
        assert "'aider'" in command_of(spawned[0])

    run(tmp_path, body)


def test_a_new_reason_for_being_down_is_said_too(tmp_path):
    async def body(rig: Rig) -> None:
        no_router = ModelsHealth(False, problem="The model router is not answering.")
        local_rig(rig, Models(no_router, DOWN, UP))
        live = rig.runner.add(local_tab(tmp_path))
        await rig.runner.start(live.tab, (24, 80))
        said = [text for _, text in rig.outputs if "unavailable" in text]
        assert len(said) == 2

    run(tmp_path, body)


def test_a_local_tab_closed_while_waiting_never_starts(tmp_path):
    async def body(rig: Rig) -> None:
        spawned = local_rig(rig, Models(DOWN))
        live = rig.runner.add(local_tab(tmp_path))
        starting = asyncio.create_task(rig.runner.start(live.tab, (24, 80)))
        await settle(lambda: live.status == NO_MODELS)
        await rig.runner.close("t")
        await asyncio.wait_for(starting, 1)
        assert spawned == []

    run(tmp_path, body)


def test_a_tab_closed_as_its_worktree_is_cut_lets_go_of_it(tmp_path, monkeypatch):
    released: list[Tab] = []

    async def body(rig: Rig) -> None:
        def cut(live: LiveTab) -> str:
            rig.runner.live.pop("t")
            live.tab.cwd = str(tmp_path / "tree")
            return ""

        monkeypatch.setattr("agent_terminal.runner.cut_worktree", cut)
        monkeypatch.setattr("agent_terminal.runner.release_worktrees", released.extend)
        spawned = local_rig(rig, Models(UP))
        tab = local_tab(tmp_path, "opencode")
        tab.worktree = True
        rig.runner.add(tab)
        await rig.runner.start(tab, (24, 80))
        assert spawned == []
        assert released == [tab]

    run(tmp_path, body)


def test_a_tab_closed_as_its_start_is_worked_out_never_starts(tmp_path, monkeypatch):
    async def body(rig: Rig) -> None:
        def closing(*args: Any) -> agents.Launch:
            rig.runner.live.pop("t")
            return first_launch(*args)

        monkeypatch.setattr("agent_terminal.runner.first_launch", closing)
        spawned = local_rig(rig, Models(UP))
        tab = local_tab(tmp_path)
        rig.runner.add(tab)
        await rig.runner.start(tab, (24, 80))
        assert spawned == []

    run(tmp_path, body)


def test_other_tabs_never_ask_the_router(tmp_path):
    async def body(rig: Rig) -> None:
        models = Models(DOWN)
        local_rig(rig, models)
        live = rig.runner.add(make_tab(tmp_path))
        await rig.runner.start(live.tab, (24, 80))
        assert models.asked == 0

    run(tmp_path, body)


def test_a_local_tool_that_never_asks_is_not_held_for_trust(tmp_path):
    async def body(rig: Rig) -> None:
        local_rig(rig, Models(UP))
        quiet = rig.runner.add(local_tab(tmp_path, "opencode"))
        await rig.runner.start(quiet.tab, (24, 80))
        assert not quiet.awaiting_trust

    run(tmp_path, body)


def test_claude_code_on_the_profile_asks_for_trust_as_claude_does(tmp_path):
    async def body(rig: Rig) -> None:
        local_rig(rig, Models(UP))
        tab = local_tab(tmp_path)
        tab.worktree = True
        live = rig.runner.add(tab)
        launch = first_launch(rig.runner._settings, live)
        assert live.awaiting_trust and live.worktree_after_trust
        assert launch.argv == [
            "claude",
            "--settings",
            str(Path("C:/clients/claude-code/settings.json")),
        ]

    run(tmp_path, body)


def test_a_clear_on_the_trust_screen_counts_only_from_the_shell(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        assert reported_state(live, "7501;state=clear") == "clear"
        live.awaiting_trust = True
        assert reported_state(live, "7501;state=clear") is None
        assert reported_state(live, "7501;state=idle") == IDLE
        assert reported_state(live, SHELL_RETURNED) == "clear"

    run(tmp_path, body)


def test_a_trust_never_saved_is_waited_on_for_a_while_and_logged(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(runner_module, "TRUST_SAVED_SECONDS", 0.1)
    settings = Settings(data_dir=tmp_path, claude_config_file=tmp_path / "claude.json")
    asyncio.run(trust_saved(settings, make_tab(tmp_path)))
    assert "no trust recorded" in caplog.text


def test_a_quiet_tool_is_read_from_its_output(tmp_path):
    async def body(rig: Rig) -> None:
        local_rig(rig, Models(UP))
        rig.runner._settings.local_quiet_seconds = 0.05
        live = rig.runner.add(local_tab(tmp_path, "opencode"))
        rig.runner.quiet.watch(live)
        rig.runner.receive(live, "> ")
        await settle(lambda: live.status == IDLE)
        assert live.status == IDLE
        rig.runner.input("t", "fix it\r")
        rig.runner.receive(live, "thinking...")
        await asyncio.sleep(0.01)
        assert live.status == WORKING
        await settle(lambda: live.status == IDLE)
        assert live.tab.attention == FINISHED

    run(tmp_path, body)


def test_the_shell_after_a_quiet_tool_is_not_read(tmp_path):
    async def body(rig: Rig) -> None:
        local_rig(rig, Models(UP))
        rig.runner._settings.local_quiet_seconds = 0.05
        live = rig.runner.add(local_tab(tmp_path, "aider"))
        rig.runner.quiet.watch(live)
        rig.runner.input("t", "\r")
        rig.runner.receive(live, "x\x1b]7501;state=clear\x1b\\")
        await asyncio.sleep(0.01)
        assert live.status == SHELL
        assert live.quiet is None and live.quiet_timer is None
        rig.runner.input("t", "dir\r")
        rig.runner.receive(live, "listing")
        await asyncio.sleep(0.1)
        assert live.status == SHELL

    run(tmp_path, body)


def test_a_tool_that_reports_its_state_is_not_read_from_quiet(tmp_path):
    async def body(rig: Rig) -> None:
        for tab in (make_tab(tmp_path), local_tab(tmp_path)):
            live = rig.runner.add(tab)
            rig.runner.quiet.watch(live)
            assert live.quiet is None

    run(tmp_path, body)


def test_an_adopted_quiet_tool_is_read_from_quiet_too(tmp_path):
    async def body(rig: Rig) -> None:
        rig.runner._sessions = Adopting()
        live = rig.runner.adopt(
            local_tab(tmp_path, "aider"), Survivor(tab_id="t", key="k", alive=True)
        )
        assert live.quiet is not None
        shell = rig.runner.adopt(
            local_tab(tmp_path, "aider"),
            Survivor(tab_id="t", key="k", alive=True, state={"status": SHELL}),
        )
        assert shell.quiet is None

    run(tmp_path, body)


def test_closing_a_quiet_tool_stops_its_check(tmp_path):
    async def body(rig: Rig) -> None:
        rig.runner._settings.local_quiet_seconds = 0.05
        live = rig.runner.add(local_tab(tmp_path, "opencode"))
        rig.runner.quiet.watch(live)
        rig.runner.receive(live, "> ")
        await settle(lambda: live.quiet_timer is not None)
        timer = live.quiet_timer
        await rig.runner.close("t")
        assert timer is not None and timer.cancelled()

    run(tmp_path, body)


def test_is_open_only_for_the_tab_s_current_process(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(make_tab(tmp_path))
        assert rig.runner.is_open(live)
        fresh = rig.runner.add(live.tab)
        assert not rig.runner.is_open(live)
        assert rig.runner.is_open(fresh)
        await rig.runner.close("t")
        assert not rig.runner.is_open(fresh)

    run(tmp_path, body)


def test_quiet_reader_ignores_an_unwatched_tab_and_stop_drops_its_look(tmp_path):
    async def body(rig: Rig) -> None:
        taken: list[str] = []

        def take(_: LiveTab, state: str) -> bool:
            taken.append(state)
            return True

        loop = asyncio.get_running_loop()
        settings = rig.runner._settings
        settings.local_quiet_seconds = 30
        reader = QuietReader(settings, loop, lambda _: True, take, lambda _: None)
        live = rig.runner.add(local_tab(tmp_path, "aider"))
        assert reader.output(live) is False and live.quiet_timer is None
        reader.watch(live)
        assert live.quiet is not None
        live.quiet.on_input("fix it\r")
        assert reader.output(live) is True
        assert taken == [WORKING]
        timer = live.quiet_timer
        reader.stop(live)
        assert timer is not None and timer.cancelled() and live.quiet_timer is None
        reader.stop(live)  # nothing pending: no error

    run(tmp_path, body)


def test_a_quiet_check_that_fires_early_looks_again(tmp_path):
    """asyncio fires a timer up to a clock tick early, 15.6 ms on Windows: a look taken
    then saw too little quiet and was never taken again, so the tab never went idle."""

    async def body(rig: Rig) -> None:
        rig.runner._settings.local_quiet_seconds = 30
        live = rig.runner.add(local_tab(tmp_path, "opencode"))
        rig.runner.quiet.watch(live)
        assert rig.runner.quiet.output(live) is False
        first = live.quiet_timer
        rig.runner.quiet._check(live)  # as if the timer fired early
        assert live.status != IDLE
        assert live.quiet_timer is not None and live.quiet_timer is not first
        rig.runner.quiet.stop(live)

    run(tmp_path, body)


def test_wait_for_models_gives_up_on_a_tab_closed_while_it_asked(tmp_path):
    async def body(rig: Rig) -> None:
        local_rig(rig, Models(DOWN))
        live = rig.runner.add(local_tab(tmp_path, "opencode"))
        seen: list[int] = []

        def open_twice(_: LiveTab) -> bool:
            seen.append(1)
            return len(seen) < 2

        events = rig.runner._events
        ready = await wait_for_models(live, rig.runner._settings, Models(DOWN), events, open_twice)
        assert ready is False
        assert live.status == NO_MODELS
        assert any("down" in text for _, text in rig.outputs)

    run(tmp_path, body)


def test_wait_for_models_says_which_backend_answered(tmp_path):
    async def body(rig: Rig) -> None:
        live = rig.runner.add(local_tab(tmp_path, "opencode"))
        events = rig.runner._events
        ready = await wait_for_models(
            live, rig.runner._settings, Models(UP), events, lambda _: True
        )
        assert ready is True
        assert live.backend == "main"
        assert rig.changes

    run(tmp_path, body)


def test_find_unfound_sessions_skips_tabs_that_know_theirs(tmp_path):
    async def body(rig: Rig) -> None:
        tab = make_tab(tmp_path, agent="codex")
        tab.session_id = "known"
        rig.runner.add(tab)
        await rig.runner.find_unfound_sessions()
        assert tab.session_id == "known"

    run(tmp_path, body)
