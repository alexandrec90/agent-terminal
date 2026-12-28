"""A worktree's work leaving one clone and arriving in another (`carry_work.py`)."""

from pathlib import Path

import pytest
from two_pcs import SESSION, clone_to, git

from agent_terminal import carry_work, gitinfo
from agent_terminal.carry_work import Diverged, Work, capture


def make_clones(base: Path) -> tuple[Path, Path]:
    """Two clones of one origin, as two PCs hold a project."""
    one, two = (clone_to(base / name / "repo", base.parent) for name in ("one", "two"))
    return one, two


def tree_in(repository: Path) -> Path:
    return repository / ".claude" / "worktrees" / "calm-otter"


def cut(repository: Path) -> Path:
    tree = tree_in(repository)
    git(repository, "worktree", "add", "-b", "worktree-calm-otter", str(tree), "origin/main")
    return tree


def change(tree: Path) -> None:
    """A commit, then an edit, a deletion and two new files, one of them ignored."""
    (tree / "committed.txt").write_text("committed\n")
    git(tree, "add", "--all")
    git(tree, "commit", "--message", "work")
    (tree / "kept.txt").write_text("edited\n")
    (tree / "gone.txt").unlink()
    (tree / "new.txt").write_text("new\n")
    (tree / ".env").write_text("SECRET=1\n")


def send(source: Path, repository: Path, base: Path, known: str | None = None) -> bool:
    work = capture(source)
    packed = base / "work.bundle"
    bundled = carry_work.bundle(source, SESSION, work, packed)
    carry_work.fetch(repository, SESSION, work, packed if bundled else None)
    return carry_work.restore(repository, tree_in(repository), SESSION, work, known)


def test_capture_leaves_the_tree_and_its_index_alone(tmp_path):
    one, _ = make_clones(tmp_path)
    tree = cut(one)
    change(tree)
    git(tree, "add", "new.txt")
    before = git(tree, "status", "--porcelain")
    work = capture(tree)
    assert git(tree, "status", "--porcelain") == before
    assert work.branch == "worktree-calm-otter"
    assert work.head == git(tree, "rev-parse", "HEAD") != work.commit
    assert capture(tree) == work, "the same files are the same commit"


def test_a_clean_tree_is_its_own_commit_and_needs_no_bundle(tmp_path):
    one, _ = make_clones(tmp_path)
    tree = cut(one)
    work = capture(tree)
    assert work.commit == work.head
    assert not carry_work.bundle(tree, SESSION, work, tmp_path / "b")
    assert not (tmp_path / "b").exists()


def test_captured_work_is_kept_under_a_ref_of_its_session(tmp_path):
    one, _ = make_clones(tmp_path)
    tree = cut(one)
    change(tree)
    work = capture(tree)
    assert carry_work.bundle(tree, SESSION, work, tmp_path / "b")
    assert git(one, "rev-parse", carry_work.carry_ref(SESSION)) == work.commit


def test_work_arrives_as_it_was_uncommitted_files_included(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    assert send(source, two, tmp_path), "the worktree was cut"
    tree = tree_in(two)
    assert git(tree, "log", "--format=%s") == git(source, "log", "--format=%s")
    assert git(tree, "status", "--porcelain") == git(source, "status", "--porcelain")
    assert (tree / "new.txt").read_text() == "new\n"
    assert not (tree / "gone.txt").exists()
    assert not (tree / ".env").exists(), "what git ignores stays behind"
    assert capture(tree) == capture(source)
    assert "locked agent-terminal tab" in git(two, "worktree", "list", "--porcelain")


def test_work_comes_back_over_what_was_last_saved(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    saved = capture(source).commit
    send(source, two, tmp_path)
    away = tree_in(two)
    (away / "new.txt").unlink()
    (away / "cafe.txt").write_text("cafe\n")
    git(away, "add", "--all")
    git(away, "commit", "--message", "from the cafe")
    (away / "kept.txt").write_text("edited again\n")
    assert not send(away, one, tmp_path, known=saved)
    assert not (source / "new.txt").exists()
    assert (source / "cafe.txt").exists()
    assert (source / "kept.txt").read_text() == "edited again\n"
    assert (source / ".env").read_text() == "SECRET=1\n", "an ignored file is untouched"
    assert git(source, "log", "-1", "--format=%s") == "from the cafe"
    assert git(source, "branch", "--show-current") == "worktree-calm-otter"
    assert git(one, "rev-parse", carry_work.before_ref(SESSION)) == saved


def test_changes_of_this_pcs_own_are_never_overwritten(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    saved = capture(source).commit
    send(source, two, tmp_path)
    (tree_in(two) / "kept.txt").write_text("there\n")
    (source / "kept.txt").write_text("here\n")
    with pytest.raises(Diverged, match="changes of its own"):
        send(tree_in(two), one, tmp_path, known=saved)
    assert (source / "kept.txt").read_text() == "here\n"


def test_a_branch_with_commits_of_its_own_is_not_moved(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    git(two, "branch", "worktree-calm-otter", "origin/main")
    other = tmp_path / "other"
    git(two, "worktree", "add", str(other), "worktree-calm-otter")
    with pytest.raises(Diverged, match="checked out"):
        send(source, two, tmp_path)
    git(other, "commit", "--allow-empty", "--message", "elsewhere")
    git(two, "worktree", "remove", str(other))
    with pytest.raises(Diverged, match="other commits"):
        send(source, two, tmp_path)


def test_a_removed_worktree_is_cut_again_though_git_still_lists_it(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    send(source, two, tmp_path)
    known = capture(tree_in(two)).commit
    tree_in(two).rename(tmp_path / "moved-away")
    (source / "new.txt").write_text("newer\n")
    assert send(source, two, tmp_path, known=known)
    assert (tree_in(two) / "new.txt").read_text() == "newer\n"


def test_a_folder_that_is_no_worktree_is_left_alone(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    tree_in(two).mkdir(parents=True)
    (tree_in(two) / "mine.txt").write_text("mine\n")
    with pytest.raises(Diverged, match="not a worktree"):
        send(source, two, tmp_path)


def test_a_detached_tree_arrives_detached(tmp_path):
    one, two = make_clones(tmp_path)
    source = cut(one)
    git(source, "checkout", "--detach")
    send(source, two, tmp_path)
    assert git(tree_in(two), "branch", "--show-current") == ""


def test_a_commit_nobody_sent_is_said(tmp_path):
    _, two = make_clones(tmp_path)
    missing = Work("b", "a" * 40, "a" * 40)
    with pytest.raises(gitinfo.GitError, match="not in this PC's copy"):
        carry_work.fetch(two, SESSION, missing, None)


def test_a_restore_that_fails_partway_puts_the_tree_back(tmp_path, monkeypatch):
    one, two = make_clones(tmp_path)
    source = cut(one)
    change(source)
    saved = capture(source)
    send(source, two, tmp_path)
    (tree_in(two) / "kept.txt").write_text("there\n")
    put, calls = carry_work._put, []

    def fail_once(folder, commit, head):
        calls.append(commit)
        put(folder, commit, head)
        if len(calls) == 1:
            raise gitinfo.GitError("a file is in use")

    monkeypatch.setattr(carry_work, "_put", fail_once)
    with pytest.raises(gitinfo.GitError, match="in use"):
        send(tree_in(two), one, tmp_path, known=saved.commit)
    assert capture(source) == saved
