"""The acceptance check's reading of a window held up by a local tab (`checks/local_waits.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

from agent_terminal.model_power import MODEL_LINE, OFF, ON, STARTING, UNREACHABLE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "local_waits.py"
spec = importlib.util.spec_from_file_location("local_waits_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 24, 12, 0)
WAITING = "local tab t1: models unavailable: No model behind 'chat' is running."
# The app's own wording, so a rewording there breaks this.
TOLD = MODEL_LINE % "off"


def line(clock: str, text: str, day: str = "2026-12-24") -> str:
    return f"{day} {clock},123 INFO agent_terminal.x: {text}\n"


def opened(clock: str, day: str = "2026-12-24") -> str:
    return line(clock, r"restoring 1 tabs from C:\data\state.json", day)


def values(*lines: str, since: dt.datetime | None = None) -> tuple[int, ...]:
    return tuple(int(row.split(" = ")[1]) for row in check.report(lines, NOW, since))


def test_a_page_told_at_once_did_not_freeze():
    log = [opened("10:00:00"), line("10:00:01", WAITING), line("10:00:03", TOLD)]
    assert values(*log) == (1, 0)


def test_a_page_told_only_once_the_models_were_back_froze():
    log = [opened("10:00:00"), line("10:00:01", WAITING), line("10:01:45", TOLD)]
    assert values(*log) == (1, 1)


def test_a_page_never_told_froze():
    log = [opened("10:00:00"), line("10:00:01", WAITING)]
    assert values(*log) == (1, 1)
    assert values(*log, line("10:05:00", "app closing"), opened("10:06:00")) == (1, 1)


def told(clock: str, state: str) -> str:
    return line(clock, MODEL_LINE % state)


START = (opened("10:00:00"), line("10:00:01", WAITING))


def test_a_page_told_there_is_no_model_here_shows_no_line():
    """`none here` hides the line, so it is the owner's symptom and not an answer."""
    hidden = [*START, told("10:00:03", "none here")]
    assert values(*hidden) == (1, 1)
    # The router was slow to come up: the line is there well within the time.
    assert values(*hidden, told("10:00:15", "off")) == (1, 0)
    assert values(*hidden, told("10:01:45", "off")) == (1, 1)


def test_a_line_that_goes_while_the_tab_waits_is_missed():
    gone = [*START, told("10:00:03", "off"), told("10:05:00", "none here")]
    assert values(*gone) == (1, 1)
    assert values(*gone, told("10:05:10", "off")) == (1, 0)


def test_models_back_end_the_wait():
    # Turned on from the line: what comes after is no part of the wait.
    turned_on = [*START, told("10:00:03", "off"), told("10:02:00", "starting")]
    after = [told("10:03:00", "on"), told("11:00:00", "none here")]
    assert values(*turned_on, *after) == (1, 0)
    # Back before the line was due, so the case never came up; back late, so it was missed.
    assert values(*START, told("10:00:05", "on")) == (0, 0)
    assert values(*START, told("10:01:45", "on")) == (1, 1)


def test_the_check_reads_the_states_the_app_tells():
    states = {MODEL_LINE % state for state in (OFF, STARTING, UNREACHABLE)}
    assert states == set(check.WAITED_WITH) and MODEL_LINE % ON == check.BACK


def test_a_start_over_at_once_says_nothing():
    closed = line("10:00:09", "app closing")
    assert values(opened("10:00:00"), line("10:00:01", WAITING), closed, opened("10:01:00")) == (
        0,
        0,
    )


def test_a_start_with_no_tab_waiting_is_no_case():
    later = line("11:00:00", WAITING)
    assert values(opened("10:00:00"), line("10:00:02", TOLD), later) == (0, 0)


def test_only_starts_since_the_install_count():
    log = [opened("10:00:00"), line("10:00:01", WAITING), "Traceback\n"]
    assert values(*log, since=dt.datetime(2026, 12, 24, 11, 0)) == (0, 0)
    assert values(opened("10:00:00", "2026-11-01"), line("10:00:01", WAITING, "2026-11-01")) == (
        0,
        0,
    )


def test_main_reads_the_log_and_counts_nothing_without_one(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DEVKIT_ACCEPTANCE_SINCE", raising=False)
    log = tmp_path / "agent-terminal.log"
    assert check.main([str(log)]) == 0
    assert "starts_with_a_local_tab_waiting = 0" in capsys.readouterr().out
    yesterday = (dt.datetime.now() - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    log.write_text(opened("10:00:00", yesterday) + line("10:00:01", WAITING, yesterday), "utf-8")
    assert check.main([str(log)]) == 0
    assert "starts_that_froze = 1" in capsys.readouterr().out
    monkeypatch.setenv("DEVKIT_ACCEPTANCE_SINCE", dt.datetime.now().astimezone().isoformat())
    assert check.main([str(log)]) == 0
    assert "starts_that_froze = 0" in capsys.readouterr().out
