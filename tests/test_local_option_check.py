"""The acceptance check's reading of when Local was offered (`checks/local_option.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

from agent_terminal.desktop import LOCAL_OPTION_LINE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "local_option.py"
spec = importlib.util.spec_from_file_location("local_option_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 24, 12, 0)


def line(answered_by: str, offered: str, day: str = "2026-12-24") -> str:
    # The app's own wording, so a rewording there breaks this.
    said = LOCAL_OPTION_LINE % (answered_by, offered)
    return f"{day} 10:00:00,123 INFO agent_terminal.desktop: {said}\n"


def values(*lines: str) -> tuple[int, ...]:
    return tuple(int(row.split(" = ")[1]) for row in check.report(lines, NOW))


def test_greyed_with_no_model_is_no_miss():
    assert values(line("nobody", "no"), line("placeholder", "no")) == (2, 0, 0)


def test_offered_with_no_model_is_a_miss():
    assert values(line("nobody", "yes"), line("placeholder", "yes")) == (2, 2, 0)


def test_with_a_model_it_must_be_offered():
    assert values(line("main", "yes"), line("main", "no")) == (0, 0, 1)


def test_old_lines_and_other_lines_are_passed_over():
    assert values(line("nobody", "yes", day="2026-11-01"), "Traceback\n") == (0, 0, 0)


def test_main_reads_the_log_and_counts_nothing_without_one(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    assert check.main([str(log)]) == 0
    assert "dialogs_with_models_off = 0" in capsys.readouterr().out
    today = dt.datetime.now().strftime("%Y-%m-%d")
    log.write_text(line("nobody", "yes", day=today), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "local_offered_while_off = 1" in capsys.readouterr().out
