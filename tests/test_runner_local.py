"""`cut_worktree`: the worktree this app cuts for a local tool that cannot cut its own."""

import subprocess
from pathlib import Path
from typing import cast

from agent_terminal import gitinfo
from agent_terminal.runner import LiveTab
from agent_terminal.runner_local import cut_worktree, release_worktrees
from agent_terminal.sessions import Session
from agent_terminal.store import Tab


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)  # noqa: S607 - fixed test commands


def repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--initial-branch", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "commit", "--allow-empty", "--message", "first")
    return repo


def live_tab(repo: Path, client: str = "aider", **fields) -> LiveTab:
    tab = Tab(
        id="t",
        project="repo",
        project_path=str(repo),
        agent="local",
        created_at=0.0,
        worktree=True,
        local_client=client,
        **fields,
    )
    # `cut_worktree` runs before the tab has a process, so there is no session to give it.
    return LiveTab(tab=tab, session=cast(Session, None))


def test_a_local_tool_gets_its_worktree_and_starts_its_conversation_afresh(tmp_path):
    repo = repository(tmp_path)
    live = live_tab(repo, updated_at=5.0, cwd=str(tmp_path / "reaped"))
    assert cut_worktree(live) == ""
    tree = Path(str(live.tab.cwd))
    assert tree.parent == repo / ".claude" / "worktrees"
    assert tree.is_dir()
    # Whatever was said in the removed tree is gone with it.
    assert live.tab.updated_at is None


def test_only_the_worktrees_this_app_cut_are_unlocked(tmp_path):
    repo = repository(tmp_path)
    claudes = tmp_path / "claudes"
    git(repo, "worktree", "add", "--lock", str(claudes))
    live = live_tab(repo)
    assert cut_worktree(live) == ""
    # Claude locks its own, and one never cut or already gone stops nothing.
    others = [
        live_tab(repo, "claude", cwd=str(claudes)).tab,
        live_tab(repo).tab,
        live_tab(repo, cwd=str(tmp_path / "gone")).tab,
    ]
    # A session taken up from another PC had its worktree cut by this app, though Claude's.
    carried = tmp_path / "carried"
    git(repo, "worktree", "add", "--lock", str(carried))
    others.append(live_tab(repo, "claude", cwd=str(carried), carried=True).tab)
    release_worktrees([*others, live.tab])
    listed = gitinfo.run_git(repo, "worktree", "list", "--porcelain").split("\n\n")
    assert [entry.split("\n")[0] for entry in listed if "\nlocked" in entry] == [
        f"worktree {claudes.as_posix()}"
    ]


def test_nothing_is_cut_for_a_tab_that_needs_none(tmp_path):
    repo = repository(tmp_path)
    for live in (live_tab(repo, "claude"), live_tab(repo, cwd=str(repo))):
        before = live.tab.cwd
        assert cut_worktree(live) == ""
        assert live.tab.cwd == before
    assert not (repo / ".claude").exists()


def test_what_git_said_is_handed_back_and_the_tab_left_as_it_was(tmp_path):
    repo = repository(tmp_path)
    (repo / ".claude").write_text("in the way")
    live = live_tab(repo)
    assert cut_worktree(live)
    assert live.tab.cwd is None
