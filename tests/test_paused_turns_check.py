"""The acceptance check's reading of the app's log (`checks/paused_turns.py`)."""

import importlib.util
from pathlib import Path

from agent_terminal.pausing import AT_WORK_LINE, CARRIES_ON_LINE, LEFT_LINE, PAUSED_LINE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "paused_turns.py"
spec = importlib.util.spec_from_file_location("paused_turns_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def line(time: str, message: str) -> str:
    return f"2026-12-31 {time},530 INFO agent_terminal.pausing: {message}"


PAUSED = line("10:00:00", PAUSED_LINE % ("s", "t"))
RESTORED = line("11:00:00", "restoring tab t (repo, 'Otters')")
TOLD = line("11:00:01", CARRIES_ON_LINE % "s")
AT_WORK = line("11:00:09", AT_WORK_LINE % "s")
LATER = line("11:30:00", "page connected")


def counts(*lines: str, since=None) -> tuple[int, ...]:
    return tuple(int(one.split(" = ")[1]) for one in check.report(lines, since))


def test_a_turn_carried_on_with_is_counted_once():
    assert counts(PAUSED, RESTORED, TOLD, AT_WORK, LATER) == (1, 0, 0)


def test_one_from_another_pc_is_told_apart():
    assert counts(TOLD, AT_WORK, LATER) == (1, 1, 0)


def test_one_whose_agent_never_starts_work_is_left_idle():
    assert counts(PAUSED, RESTORED, LATER) == (1, 0, 1), "never told"
    assert counts(PAUSED, RESTORED, TOLD, LATER) == (1, 0, 1), "told, and did nothing"
    assert counts(PAUSED, RESTORED, line("11:30:00", "app closing")) == (1, 0, 1)


def test_one_still_starting_or_left_to_another_pc_is_not():
    assert counts(PAUSED, RESTORED, TOLD) == (1, 0, 0)
    assert counts(PAUSED, RESTORED, line("11:00:30", "app closing"), LATER) == (1, 0, 0)
    assert counts(PAUSED, RESTORED, line("11:00:02", LEFT_LINE % "s"), LATER) == (1, 0, 0)


def test_only_what_is_stamped_and_since_the_install_counts():
    assert counts("Traceback", PAUSED, LATER) == (0, 0, 0)
    assert counts(TOLD, LATER, since=check.dt.datetime(2026, 12, 31, 11, 10)) == (0, 0, 0)


def test_main_prints_what_the_check_reads(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DEVKIT_ACCEPTANCE_SINCE", raising=False)
    log = tmp_path / "agent-terminal.log"
    log.write_text("\n".join([PAUSED, RESTORED, TOLD, AT_WORK]), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "paused_turns_reopened = 1",
        "of_them_from_another_pc = 0",
        "left_idle = 0",
    ]
