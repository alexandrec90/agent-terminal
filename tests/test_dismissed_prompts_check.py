"""The acceptance check's reading of what agent tabs showed after a prompt was dismissed
unanswered (`checks/dismissed_prompts.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "dismissed_prompts.py"
spec = importlib.util.spec_from_file_location("dismissed_prompts_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 20, 12, 0)


def line(shows: str, day: str = "2026-12-19") -> str:
    return (
        f"{day} 10:00:00,123 INFO agent_terminal.runner: tab ab12 left a prompt "
        f"unanswered, and shows {shows}\n"
    )


def values(*lines: str) -> dict[str, int]:
    return {name: int(value) for name, value in (r.split(" = ") for r in check.report(lines, NOW))}


def test_each_dismissal_is_counted_and_the_still_asking_ones_apart():
    found = values(line("idle"), line("input"), line("idle"))
    assert (found["dismissed_prompts"], found["shown_input"]) == (3, 1)


def test_old_lines_and_other_lines_are_passed_over():
    found = values(line("input", day="2026-11-01"), "Traceback (most recent call)\n")
    assert set(found.values()) == {0}


def test_main_reads_the_log(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    log.write_text(line("input"), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "shown_input = 1" in capsys.readouterr().out


def test_main_counts_nothing_without_a_log(tmp_path, capsys):
    assert check.main([str(tmp_path / "missing.log")]) == 0
    out = capsys.readouterr().out
    assert "dismissed_prompts = 0" in out
    assert "shown_input = 0" in out


def test_the_runner_writes_the_line_the_check_reads():
    # The check reads the runner's own log line: a rewording on either side breaks it.
    runner = (SCRIPT.parents[1] / "agent_terminal" / "runner.py").read_text(encoding="utf-8")
    logged = "tab %s left a prompt unanswered, and shows %s"
    assert logged in runner
    sample = f"2026-12-19 10:00:00,123 INFO agent_terminal.runner: {logged % ('ab12', 'idle')}"
    assert check.LINE.match(sample)
