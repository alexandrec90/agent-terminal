"""A turn the app's close cuts off, and the start that carries on with it (`pausing.py`)."""

from pathlib import Path

import pytest

from agent_terminal import pausing
from agent_terminal.attention import BLOCKED, IDLE, SHELL, STARTING, WORKING
from agent_terminal.runner import LiveTab, first_launch
from agent_terminal.settings import Settings
from agent_terminal.store import Tab


def make_live(status: str = IDLE, agent: str = "claude", **fields) -> LiveTab:
    tab = Tab(
        id="t", project="p", project_path="p", agent=agent, created_at=1.0, session_id="s", **fields
    )
    return LiveTab(tab=tab, session=None, status=status)


@pytest.mark.parametrize(
    ("status", "agent", "mid_turn"),
    [
        (WORKING, "claude", True),
        (BLOCKED, "claude", True),
        (IDLE, "claude", False),
        (SHELL, "claude", False),
        (WORKING, "codex", False),
    ],
)
def test_a_tab_is_mid_turn_while_its_claude_is_busy(status, agent, mid_turn):
    live = make_live(status, agent, mid_turn=not mid_turn)
    pausing.note_state(live)
    assert live.tab.mid_turn is mid_turn


def test_the_trust_screen_is_no_turn():
    live = make_live(BLOCKED)
    live.awaiting_trust = True
    pausing.note_state(live)
    assert not live.tab.mid_turn


def test_a_paused_turn_stays_paused_until_its_agent_is_at_work(caplog):
    caplog.set_level("INFO", logger="agent_terminal.pausing")
    live = make_live(STARTING, mid_turn=True)
    pausing.note_start(live)
    assert pausing.CARRIES_ON_LINE % "s" in caplog.messages
    pausing.note_state(live)
    assert live.tab.mid_turn, "a title, before it is up"
    live.status = IDLE
    pausing.note_state(live)
    assert live.tab.mid_turn, "idle, before it takes the message: closed now, it is still paused"
    live.status = WORKING
    pausing.note_state(live)
    assert pausing.AT_WORK_LINE % "s" in caplog.messages
    live.status = IDLE
    pausing.note_state(live)
    assert not live.tab.mid_turn


def test_a_tab_that_was_resting_is_resumed_with_nothing_said(caplog):
    caplog.set_level("INFO", logger="agent_terminal.pausing")
    live = make_live()
    assert pausing.prompt_for(live.tab) is None
    pausing.note_start(live)
    pausing.leave_to_other_pc(live.tab)
    pausing.log_paused([live.tab])
    assert not live.carrying_on and caplog.messages == []


def test_a_turn_gone_on_elsewhere_is_left_alone(caplog):
    caplog.set_level("INFO", logger="agent_terminal.pausing")
    live = make_live(mid_turn=True)
    pausing.leave_to_other_pc(live.tab)
    assert not live.tab.mid_turn and caplog.messages == [pausing.LEFT_LINE % "s"]


def launched(tmp_path: Path, live: LiveTab) -> list[str]:
    settings = Settings(
        data_dir=tmp_path, claude_home=tmp_path, claude_config_file=tmp_path / "claude.json"
    )
    return first_launch(settings, live).argv


def test_only_a_session_with_something_said_is_told_to_carry_on(tmp_path):
    live = make_live(mid_turn=True)
    assert pausing.CARRY_ON_PROMPT not in launched(tmp_path, live)
    assert not live.carrying_on
    transcript = tmp_path / "projects" / "p" / "s.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    assert launched(tmp_path, live)[-3:] == ["--resume", "s", pausing.CARRY_ON_PROMPT]
    assert live.carrying_on


def test_the_message_survives_a_command_line():
    assert not set('"\n\r') & set(pausing.CARRY_ON_PROMPT)
