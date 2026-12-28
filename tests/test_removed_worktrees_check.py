"""The acceptance check's reading of what a tab offered once its worktree was removed
(`checks/removed_worktrees.py`)."""

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

from agent_terminal.removed_worktrees import GONE, KEPT
from agent_terminal.removed_worktrees import LINE as LOGGED

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "removed_worktrees.py"
spec = importlib.util.spec_from_file_location("removed_worktrees_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = check  # where `@dataclass` looks its module up
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 23, 12, 0)
TREE = "C:\\repo\\.claude\\worktrees\\calm-otter"


def logged(said: str, at: str = "10:00:00", day: str = "2026-12-22") -> str:
    return f"{day} {at},123 INFO agent_terminal.{said}\n"


def line(
    tab: str,
    work: str,
    offer: str,
    at: str = "10:00:00",
    folder: str = KEPT,
    day: str = "2026-12-22",
) -> str:
    # The app's own wording, so a rewording there breaks this.
    said = LOGGED % (tab, TREE, folder, "C:\\repo", work, offer)
    return logged(f"removed_worktrees: {said}", at, day)


def closing(at: str, day: str = "2026-12-22") -> str:
    return logged("server: app closing", at, day)


def starting(at: str) -> str:
    return logged("manager: restoring 3 tabs from C:\\data\\state.json", at)


def values(*lines: str) -> tuple[int, int]:
    """`(kept folders with work, work without its button)`."""
    with_work, missed = check.report(lines, NOW)
    return int(with_work.split(" = ")[1]), int(missed.split(" = ")[1])


def test_a_tab_offering_to_ship_its_work_is_no_miss():
    assert values(line("a1", "create", "create")) == (1, 0)


def test_a_tab_with_work_and_no_button_is_a_miss():
    assert values(line("a1", "create", "nothing"), line("b2", "push", "push")) == (2, 1)


def test_work_that_stood_without_a_button_is_a_miss_though_shipped_since():
    """The checker's own case (2026-12-27): nothing offered for two hours, then shipped by
    hand, read as a tab with work and no miss."""
    stood = line("a1", "create", "nothing", "10:00:00")
    assert values(stood, line("a1", "nothing", "nothing", "12:00:00")) == (1, 1)
    assert values(stood, line("a1", "create", "create", "12:00:00")) == (1, 1)
    assert values(stood, logged("manager: closing tab a1 (repo, 'Work')", "12:00:00")) == (1, 1)


def test_the_two_minutes_the_owner_saw_are_a_miss_and_the_forty_seconds_are_not():
    began = line("a1", "create", "nothing", "10:00:00")
    assert values(began, line("a1", "create", "create", "10:00:40")) == (1, 0)
    assert values(began, line("a1", "create", "create", "10:02:00")) == (1, 1)


def test_another_button_than_the_works_own_is_a_miss_too():
    began = line("a1", "create", "follow_up", "10:00:00")
    assert values(began, line("a1", "create", "create", "10:00:21")) == (1, 0)
    assert values(began, line("a1", "create", "create", "10:05:00")) == (1, 1)


def test_work_shipped_before_its_button_was_due_shows_nothing():
    began = line("a1", "create", "nothing", "10:00:00")
    assert values(began, line("a1", "nothing", "nothing", "10:00:20")) == (0, 0)


def test_a_restart_goes_on_with_the_same_stretch():
    began = line("a1", "create", "nothing", "10:00:00")
    shut, again = closing("10:00:50"), line("a1", "create", "nothing", "10:01:10")
    late, soon = (line("a1", "create", "create", at) for at in ("10:01:40", "10:01:15"))
    assert values(began, shut, again, late) == (1, 1), "80 s of the app being open"
    assert values(began, shut, again, soon) == (1, 0), "55 s of it"


def test_the_time_the_app_is_closed_or_dead_is_not_counted():
    began = line("a1", "create", "nothing", "10:00:00")
    assert values(began, closing("10:00:10")) == (0, 0)
    alive = logged("sleeper: putting tab b2 to sleep", "10:00:20")
    assert values(began, alive, starting("11:30:00")) == (0, 0), "killed, with no closing said"


def test_a_tab_whose_folder_went_is_no_case_but_can_be_a_miss():
    """That one offered Create PR all along, so it says nothing of the one that did not."""
    assert values(line("a1", "create", "create", folder=GONE)) == (0, 0)
    assert values(line("a1", "create", "nothing", folder=GONE)) == (0, 1)


def test_a_line_from_a_build_that_did_not_name_the_folder_is_passed_over():
    old = line("a1", "create", "nothing").replace(", its folder kept", "")
    assert values(old) == (0, 0)


def test_a_tab_whose_work_has_shipped_still_counts_as_a_case():
    shipped = line("a1", "nothing", "nothing", "10:05:00")
    assert values(line("a1", "create", "create"), shipped) == (1, 0)


def test_a_tab_with_nothing_to_ship_is_no_case():
    assert values(line("a1", "nothing", "nothing")) == (0, 0)


@pytest.mark.parametrize("offer", ["nothing", "create"])
def test_old_lines_and_other_lines_are_passed_over(offer):
    old = line("a1", "create", offer, day="2026-11-01")
    shut = closing("11:00:00", day="2026-11-01")
    recent = logged("sleeper: putting tab b2 to sleep")
    assert values(old, "Traceback (most recent call last):\n", shut, recent) == (0, 0)


def test_main_reads_the_log_and_counts_nothing_without_one(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    assert check.main([str(log)]) == 0
    assert "kept_folders_with_work = 0" in capsys.readouterr().out
    yesterday = (dt.datetime.now() - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    log.write_text(line("a1", "create", "nothing", day=yesterday), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "work_without_its_button = 1" in capsys.readouterr().out
