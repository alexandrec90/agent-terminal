"""The log's record of tabs whose worktree was removed (`agent_terminal/removed_worktrees.py`)."""

from pathlib import Path

import pytest

from agent_terminal.delivery import DeliveryReader
from agent_terminal.removed_worktrees import RemovedWorktrees, went_on_in
from agent_terminal.session_branch import SessionBranches
from agent_terminal.store import Tab


@pytest.fixture
def tab(tmp_path: Path) -> Tab:
    return Tab(
        id="t",
        project="repo",
        project_path=str(tmp_path),
        agent="claude",
        created_at=0.0,
        worktree=True,
        cwd=str(tmp_path / "tree"),
    )


def test_a_session_that_left_a_removed_worktree_is_found(tab, tmp_path):
    assert went_on_in(tab, tmp_path) == tmp_path
    # Windows keeps the folder of a worktree a process stands in, emptied.
    (tmp_path / "tree").mkdir()
    assert went_on_in(tab, tmp_path) == tmp_path


def test_a_worktree_still_there_is_not_lost(tab, tmp_path):
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / ".git").write_text("gitdir: elsewhere")
    assert went_on_in(tab, tmp_path) is None


def test_a_session_that_went_nowhere_else_is_passed_over(tab, tmp_path):
    (tmp_path / "tree" / "sub").mkdir(parents=True)
    assert went_on_in(tab, None) is None
    assert went_on_in(tab, tmp_path / "tree") is None
    assert went_on_in(tab, tmp_path / "tree" / "sub") is None
    assert went_on_in(tab, tmp_path / "gone") is None


def test_a_tab_with_no_worktree_of_its_own_has_none_to_lose(tab, tmp_path):
    tab.cwd = None
    assert went_on_in(tab, tmp_path) is None
    tab.cwd, tab.worktree = str(tmp_path / "tree"), False
    assert went_on_in(tab, tmp_path) is None


def test_a_line_is_logged_again_only_when_it_changes(tab, tmp_path, caplog):
    noted = RemovedWorktrees(
        SessionBranches(tmp_path / "claude"), DeliveryReader(tmp_path / "devkit", tmp_path)
    )
    with caplog.at_level("INFO"):
        noted.note(tab, tmp_path, "create", "")
        noted.note(tab, tmp_path, "create", "")
        noted.note(tab, tmp_path, "create", "create")
    start = (
        f"tab t lost its worktree {tab.cwd}, its folder gone, went on in {tmp_path} with "
        "create to ship"
    )
    assert caplog.messages == [f"{start}, and offers nothing", f"{start}, and offers create"]


def test_a_folder_windows_kept_is_told_from_one_that_is_gone(tab, tmp_path, caplog):
    noted = RemovedWorktrees(
        SessionBranches(tmp_path / "claude"), DeliveryReader(tmp_path / "devkit", tmp_path)
    )
    (tmp_path / "tree").mkdir()
    with caplog.at_level("INFO"):
        noted.note(tab, tmp_path, "create", "create")
        (tmp_path / "tree").rmdir()
        noted.note(tab, tmp_path, "create", "create")
    assert ["its folder kept" in said for said in caplog.messages] == [True, False]
