"""The acceptance check's reading of the app's log (`checks/other_pcs.py`)."""

import importlib.util
from pathlib import Path

from agent_terminal.carry_sync import SHOWN_LINE
from agent_terminal.history import OFFERED_LINE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "other_pcs.py"
spec = importlib.util.spec_from_file_location("other_pcs_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_the_apps_own_lines_are_counted():
    lines = [SHOWN_LINE % (17, 17), OFFERED_LINE % 3, "page disconnected", OFFERED_LINE % 1]
    assert check.report(lines) == [
        "sessions_outside_their_project = 0",
        "dialogs_offering_other_pcs = 2",
    ]


def test_the_most_ever_outside_their_project_is_said(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    log.write_text("\n".join([SHOWN_LINE % (17, 1), SHOWN_LINE % (2, 2)]), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "sessions_outside_their_project = 16",
        "dialogs_offering_other_pcs = 0",
    ]
