"""The acceptance check's reading of whether the model's line was shown (`checks/model_line.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

from agent_terminal.model_power import MODEL_LINE, NONE_HERE, OFF, UNREACHABLE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "model_line.py"
spec = importlib.util.spec_from_file_location("model_line_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SINCE = dt.datetime(2026, 12, 28)
OPENED = r"restoring 1 tabs from C:\data\state.json"


def values(*texts: str, day: str = "2026-12-28") -> tuple[int, ...]:
    log = [f"{day} 10:00:00,123 INFO agent_terminal.x: {text}\n" for text in texts]
    return tuple(int(row.split(" = ")[1]) for row in check.report(["Traceback\n", *log], SINCE))


def told(state: str) -> str:
    # The app's own wording, so a rewording there breaks this.
    return MODEL_LINE % state


def test_a_start_told_of_a_model_showed_its_line():
    assert values(OPENED, told(OFF)) == (1, 0)
    assert values(OPENED, told(UNREACHABLE)) == (1, 0)
    assert values(OPENED, told(NONE_HERE), told(OFF)) == (1, 0), "the router came up late"


def test_a_start_told_only_of_none_did_not():
    assert values(OPENED, told(NONE_HERE), OPENED, told(OFF)) == (2, 1)


def test_a_start_over_before_it_was_told_says_nothing():
    assert values(told(NONE_HERE), OPENED) == (0, 0)


def test_only_starts_since_the_install_count():
    assert values(OPENED, told(NONE_HERE), day="2026-12-27") == (0, 0)


def test_main_reads_the_log_and_counts_nothing_without_one(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("DEVKIT_ACCEPTANCE_SINCE", raising=False)
    log = tmp_path / "agent-terminal.log"
    assert check.main([str(log)]) == 0
    assert "starts_told = 0" in capsys.readouterr().out
    yesterday = (dt.datetime.now() - dt.timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    line = f"{yesterday},123 INFO agent_terminal.x: "
    log.write_text(f"{line}{OPENED}\n{line}{told(NONE_HERE)}\n", "utf-8")
    assert check.main([str(log)]) == 0
    assert "starts_without_the_line = 1" in capsys.readouterr().out
    monkeypatch.setenv("DEVKIT_ACCEPTANCE_SINCE", dt.datetime.now().astimezone().isoformat())
    assert check.main([str(log)]) == 0
    assert "starts_told = 0" in capsys.readouterr().out
