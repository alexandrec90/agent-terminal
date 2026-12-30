"""The acceptance check's reading of the app's log (`checks/other_pcs.py`)."""

import importlib.util
from pathlib import Path

from agent_terminal.carry_shelf import LEFT_OUT_LINE
from agent_terminal.carry_sync import OPENED_LINE, SHOWN_LINE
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
        "closed_here_open_elsewhere = 0",
        "came_back_after_closing = 0",
        "loaded_after_moving_on = 0",
        "yanked_back = 0",
    ]


def test_a_view_taken_from_the_user_is_told_from_one_left_alone():
    lines = [
        line("15:00:00", OPENED_LINE % (True, True)),
        line("16:00:00", OPENED_LINE % (False, False)),
        line("16:01:00", OPENED_LINE % (True, False)),
        "no stamp: " + OPENED_LINE % (True, True),
    ]
    assert check.views(lines) == ["loaded_after_moving_on = 2", "yanked_back = 1"]
    since = check.dt.datetime(2026, 12, 29, 15, 30)
    assert check.views(lines, since) == ["loaded_after_moving_on = 1", "yanked_back = 0"]


def line(time: str, message: str) -> str:
    return f"2026-12-29 {time},530 INFO agent_terminal.manager: {message}"


# As the app logged it on 2026-12-29, but for the last line, the fix's own.
CAME_BACK = [
    line("15:14:50", SHOWN_LINE % (15, 15)),
    line("15:17:18", "closing tab 88c6e765 (vs-code, 'Google Maps route history access')"),
    line("15:17:26", SHOWN_LINE % (16, 16)),
    line("15:30:00", LEFT_OUT_LINE % "00b0e085"),
]


def test_a_closed_tab_that_came_back_is_told_from_one_left_out():
    assert check.closes(CAME_BACK) == [
        "closed_here_open_elsewhere = 2",
        "came_back_after_closing = 1",
    ]


def test_a_list_that_grows_long_after_a_close_is_not_the_closed_tab():
    later = [*CAME_BACK[:2], line("15:19:00", SHOWN_LINE % (16, 16))]
    assert check.closes(later)[1] == "came_back_after_closing = 0"


def test_what_came_before_the_install_is_not_counted(monkeypatch):
    monkeypatch.delenv("DEVKIT_ACCEPTANCE_SINCE", raising=False)
    assert check.installed_at() is None
    monkeypatch.setenv("DEVKIT_ACCEPTANCE_SINCE", "2026-12-29T15:20:00")
    assert check.closes(CAME_BACK, check.installed_at()) == [
        "closed_here_open_elsewhere = 1",
        "came_back_after_closing = 0",
    ]
