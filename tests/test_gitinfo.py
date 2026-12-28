import subprocess

import pytest

from agent_terminal import gitinfo
from agent_terminal.gitinfo import (
    GitError,
    commit_everything,
    contains_commit,
    current_branch,
    git_dir,
    has_commits,
    main_checkout,
    parse_worktrees,
    run_git,
    worktrees,
)


def git(folder, *args):
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)  # noqa: S607 - fixed test commands


def identify(folder):
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "config", "user.name", "Test")


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--initial-branch", "main")
    identify(repo)
    (repo / "file.txt").write_text("x")
    git(repo, "add", "--all")
    git(repo, "commit", "--message", "first")
    return repo


@pytest.fixture
def linked(repository, tmp_path):
    tree = tmp_path / "tree"
    git(repository, "worktree", "add", str(tree), "-b", "task")
    return tree


class TestFolderStands:
    def test_a_worktree_and_its_subfolders_do(self, repository):
        tree = gitinfo.add_worktree(repository, "calm-otter")
        below = tree / "sub"
        below.mkdir()
        assert gitinfo.folder_stands(tree)
        assert gitinfo.folder_stands(below)

    def test_a_folder_that_is_not_there_does_not(self, tmp_path):
        assert not gitinfo.folder_stands(tmp_path / "gone")

    def test_what_windows_keeps_of_a_removed_worktree_does_not(self, repository):
        tree = gitinfo.add_worktree(repository, "calm-otter")
        git(repository, "worktree", "remove", "--force", "--force", str(tree))
        below = tree / "sub"
        below.mkdir(parents=True)
        assert not gitinfo.folder_stands(tree)
        assert not gitinfo.folder_stands(below)

    def test_a_folder_that_was_never_a_worktree_does(self, repository, tmp_path):
        assert gitinfo.folder_stands(repository)
        assert gitinfo.folder_stands(tmp_path)


class TestInMainCheckout:
    def test_the_checkout_and_its_subfolders_are(self, repository):
        below = repository / "sub"
        below.mkdir()
        assert gitinfo.in_main_checkout(repository)
        assert gitinfo.in_main_checkout(below)

    def test_a_linked_worktree_is_not(self, linked):
        assert not gitinfo.in_main_checkout(linked)

    def test_outside_a_repository_is_not(self, tmp_path):
        assert not gitinfo.in_main_checkout(tmp_path)


class TestGitDir:
    def test_finds_a_repository_from_its_root(self, repository):
        assert git_dir(repository) == repository / ".git"

    def test_finds_it_from_below(self, repository):
        below = repository / "a" / "b"
        below.mkdir(parents=True)
        assert git_dir(below) == repository / ".git"

    def test_outside_a_repository_is_none(self, tmp_path):
        assert git_dir(tmp_path) is None

    def test_follows_a_linked_worktrees_file(self, repository, linked):
        assert git_dir(linked).parent == (repository / ".git" / "worktrees").resolve()

    def test_a_malformed_git_file_is_no_repository(self, tmp_path):
        (tmp_path / ".git").write_text("not a pointer")
        assert git_dir(tmp_path) is None


class TestMainCheckout:
    def test_of_the_checkout_itself(self, repository):
        assert main_checkout(repository) == repository

    def test_of_a_subfolder(self, repository):
        below = repository / "sub"
        below.mkdir()
        assert main_checkout(below) == repository

    def test_of_a_linked_worktree(self, repository, linked):
        assert main_checkout(linked) == repository.resolve()

    def test_outside_a_repository(self, tmp_path):
        assert main_checkout(tmp_path) is None


class TestCurrentBranch:
    def test_reads_the_branch(self, repository):
        assert current_branch(repository) == "main"

    def test_reads_a_linked_worktrees_own_branch(self, linked):
        assert current_branch(linked) == "task"

    def test_detached_has_none(self, repository):
        git(repository, "checkout", "--detach")
        assert current_branch(repository) is None

    def test_outside_a_repository(self, tmp_path):
        assert current_branch(tmp_path) is None


class TestRunGit:
    def test_returns_output(self, repository):
        assert run_git(repository, "branch", "--show-current").strip() == "main"

    def test_a_failure_carries_gits_words(self, repository):
        with pytest.raises(GitError, match="ambiguous argument"):
            run_git(repository, "rev-parse", "no-such-ref")

    def test_git_missing_is_a_git_error(self, repository, monkeypatch):
        def absent(*_args, **_kwargs):
            raise FileNotFoundError("git")

        monkeypatch.setattr(gitinfo.subprocess, "run", absent)
        with pytest.raises(GitError, match="could not run"):
            run_git(repository, "status")


class TestHasCommits:
    def test_a_repository_with_one(self, repository):
        assert has_commits(repository)

    def test_a_new_repository(self, tmp_path):
        git(tmp_path, "init")
        assert not has_commits(tmp_path)


def test_parse_worktrees_maps_branches_and_skips_detached():
    porcelain = (
        "worktree C:/repo\nHEAD 1\nbranch refs/heads/main\n\n"
        "worktree C:/repo/.claude/worktrees/x\nHEAD 2\nbranch refs/heads/worktree-x\nlocked\n\n"
        "worktree C:/previews/y\nHEAD 3\ndetached\n\n"
    )
    trees = parse_worktrees(porcelain)
    assert set(trees) == {"main", "worktree-x"}
    assert trees["worktree-x"].name == "x"


def test_worktrees_lists_a_real_repository(repository, linked):
    assert set(worktrees(repository)) == {"main", "task"}


class TestAddWorktree:
    def test_laid_out_as_claude_lays_out_its_own(self, repository):
        tree = gitinfo.add_worktree(repository, "local-ab12")
        assert tree == repository / ".claude" / "worktrees" / "local-ab12"
        assert current_branch(tree) == "worktree-local-ab12"
        assert main_checkout(tree) == repository
        assert (tree / "file.txt").read_text() == "x"

    def test_a_repository_with_no_origin_starts_from_head(self, repository):
        assert gitinfo.worktree_base(repository) == "HEAD"

    def test_one_with_an_origin_starts_from_its_default_branch(self, repository, tmp_path):
        # Origin moves on, and the checkout does not: the tree starts where origin is.
        # The commit is made in `repository`, which has no remote of its own: a machine's
        # branch policy may refuse a commit on a clone's `main`.
        clone = tmp_path / "clone"
        git(tmp_path, "clone", "--quiet", str(repository), str(clone))
        (repository / "new.txt").write_text("y")
        git(repository, "add", "--all")
        git(repository, "commit", "--message", "second")
        git(clone, "fetch", "--quiet")
        assert gitinfo.worktree_base(clone) == "origin/HEAD"
        tree = gitinfo.add_worktree(clone, "local-cd34")
        assert (tree / "new.txt").is_file()
        assert not (clone / "new.txt").exists()

    def test_locked_until_it_is_unlocked(self, repository):
        tree = gitinfo.add_worktree(repository, "local-ab12")
        with pytest.raises(GitError):
            gitinfo.run_git(repository, "worktree", "remove", str(tree))
        gitinfo.unlock_worktree(repository, tree)
        with pytest.raises(GitError):
            gitinfo.unlock_worktree(repository, tree)
        gitinfo.run_git(repository, "worktree", "remove", str(tree))
        assert not tree.exists()

    def test_a_name_taken_is_gits_refusal(self, repository):
        gitinfo.add_worktree(repository, "local-ab12")
        with pytest.raises(GitError):
            gitinfo.add_worktree(repository, "local-ab12")


def test_worktrees_outside_a_repository_is_empty(tmp_path):
    assert worktrees(tmp_path) == {}


class TestCommitEverything:
    def test_makes_a_repository_of_a_plain_folder(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "T")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
        monkeypatch.setenv("GIT_COMMITTER_NAME", "T")
        monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")
        (tmp_path / "kept.txt").write_text("x")
        commit_everything(tmp_path)
        assert has_commits(tmp_path)
        assert "kept.txt" in run_git(tmp_path, "ls-files")

    def test_gives_an_empty_repository_its_first_commit(self, tmp_path):
        git(tmp_path, "init")
        identify(tmp_path)
        commit_everything(tmp_path)
        assert has_commits(tmp_path)

    def test_an_empty_folder_still_gets_a_commit_to_cut_from(self, tmp_path):
        git(tmp_path, "init")
        identify(tmp_path)
        commit_everything(tmp_path)
        assert run_git(tmp_path, "ls-files") == ""


def test_git_is_run_with_the_variables_asked_for(repository, tmp_path):
    own = {"GIT_INDEX_FILE": str(tmp_path / "own-index")}
    assert run_git(repository, "ls-files") != ""
    assert run_git(repository, "ls-files", env=own) == ""


class TestContainsCommit:
    def test_within_another_commit(self, repository):
        first = run_git(repository, "rev-parse", "HEAD").strip()
        git(repository, "commit", "--allow-empty", "--message", "second")
        second = run_git(repository, "rev-parse", "HEAD").strip()
        assert contains_commit(repository, first, second)
        assert not contains_commit(repository, second, first)

    def test_within_something_that_is_not_a_hash(self, repository):
        first = run_git(repository, "rev-parse", "HEAD").strip()
        assert not contains_commit(repository, first, "")
        assert not contains_commit(repository, first, "--all")

    def test_true_for_a_commit_in_heads_history(self, repository):
        head = run_git(repository, "rev-parse", "HEAD").strip()
        assert contains_commit(repository, head) is True

    def test_false_for_a_commit_not_fetched(self, repository):
        assert contains_commit(repository, "0123456789abcdef" * 2 + "01234567") is False

    def test_false_for_a_commit_on_another_branch(self, repository):
        git(repository, "switch", "--create", "side")
        git(repository, "commit", "--allow-empty", "--message", "side")
        side = run_git(repository, "rev-parse", "HEAD").strip()
        git(repository, "switch", "main")
        assert contains_commit(repository, side) is False

    @pytest.mark.parametrize("given", ["", "HEAD", "--all", "-x", "ABCDEF0", "abc"])
    def test_anything_but_a_hash_is_refused_before_git_sees_it(self, repository, given):
        assert contains_commit(repository, given) is False
