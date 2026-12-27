"""The acceptance check's reading of what a tab offered once its worktree was removed
(`checks/removed_worktrees.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

from agent_terminal.removed_worktrees import GONE, KEPT
from agent_terminal.removed_worktrees import LINE as LOGGED

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "removed_worktrees.py"
spec = importlib.util.spec_from_file_location("removed_worktrees_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 23, 12, 0)
TREE = "C:\\repo\\.claude\\worktrees\\calm-otter"


def line(tab: str, work: str, offer: str, day: str = "2026-12-22", folder: str = KEPT) -> str:
    # The app's own wording, so a rewording there breaks this.
    said = LOGGED % (tab, TREE, folder, "C:\\repo", work, offer)
    return f"{day} 10:00:00,123 INFO agent_terminal.removed_worktrees: {said}\n"


def values(*lines: str) -> tuple[int, int]:
    with_work, missed = check.report(lines, NOW)
    return int(with_work.split(" = ")[1]), int(missed.split(" = ")[1])


def test_a_tab_offering_to_ship_its_work_is_no_miss():
    assert values(line("a1", "create", "create")) == (1, 0)


def test_a_tab_with_work_and_no_button_is_a_miss():
    assert values(line("a1", "create", "nothing"), line("b2", "push", "push")) == (2, 1)


def test_a_tab_whose_folder_went_is_no_case_but_can_be_a_miss():
    """That one offered Create PR all along, so it says nothing of the one that did not."""
    assert values(line("a1", "create", "create", folder=GONE)) == (0, 0)
    assert values(line("a1", "create", "nothing", folder=GONE)) == (0, 1)


def test_a_line_from_a_build_that_did_not_name_the_folder_is_passed_over():
    old = line("a1", "create", "nothing").replace(", its folder kept", "")
    assert values(old) == (0, 0)


def test_a_tab_that_catches_up_is_no_miss():
    assert values(line("a1", "create", "nothing"), line("a1", "create", "create")) == (1, 0)


def test_a_tab_whose_work_has_shipped_still_counts_as_a_case():
    assert values(line("a1", "create", "create"), line("a1", "nothing", "nothing")) == (1, 0)


def test_a_tab_with_nothing_to_ship_is_no_case():
    assert values(line("a1", "nothing", "nothing")) == (0, 0)


def test_old_lines_and_other_lines_are_passed_over():
    old = line("a1", "create", "nothing", day="2026-11-01")
    assert values(old, "Traceback (most recent call last):\n") == (0, 0)


def test_main_reads_the_log_and_counts_nothing_without_one(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    assert check.main([str(log)]) == 0
    assert "kept_folders_with_work = 0" in capsys.readouterr().out
    today = dt.datetime.now().strftime("%Y-%m-%d")
    log.write_text(line("a1", "create", "nothing", day=today), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "work_without_a_button = 1" in capsys.readouterr().out
