"""What a folder is to git.

Most of this reads `.git` directly rather than spawning git: a tab's branch is looked at
every few seconds, for every tab, and a process each time would be felt.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

GIT_TIMEOUT_SECONDS = 60
# The app is a windowless GUI process: without this, each spawn flashes a console.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HEAD_BRANCH_PREFIX = "ref: refs/heads/"
GITDIR_PREFIX = "gitdir:"
FIRST_COMMIT_MESSAGE = "Initial commit"
COMMIT_HASH = re.compile(r"[0-9a-f]{7,64}")
# Where in a repository its agents' worktrees are cut.
WORKTREES_DIR = Path(".claude") / "worktrees"


class GitError(Exception):
    """A git command failed. The text is git's own, fit to show the user."""


def git_dir(folder: Path) -> Path | None:
    """The git directory governing `folder`, looking upward, or None outside a repository.
    A linked worktree's `.git` is a file naming its directory under the main checkout."""
    for candidate in (folder, *folder.parents):
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            return _linked_git_dir(dot_git)
    return None


def _linked_git_dir(dot_git: Path) -> Path | None:
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith(GITDIR_PREFIX):
        return None
    return (dot_git.parent / text.removeprefix(GITDIR_PREFIX).strip()).resolve()


def main_checkout(folder: Path) -> Path | None:
    """The repository's main checkout, whichever of its folders or worktrees `folder` is.
    It is what `claude -w` works from wherever it is started, and what names a repository."""
    found = git_dir(folder)
    if found is None:
        return None
    if found.parent.name == "worktrees":
        return found.parent.parent.parent
    return found.parent


def in_main_checkout(folder: Path) -> bool:
    """Whether `folder` is in a repository's main checkout, not one of its worktrees."""
    found = git_dir(folder)
    return found is not None and found.parent.name != "worktrees"


def folder_stands(folder: Path) -> bool:
    """Whether `folder` is there to work in. What is left of a removed worktree is not:
    Windows keeps a folder some process runs in, emptied of all git had there, and git
    then looks upward from it and answers for the main checkout."""
    if not folder.is_dir():
        return False
    for candidate in (folder, *folder.parents):
        if candidate.parent.parts[-2:] == WORKTREES_DIR.parts:
            return (candidate / ".git").exists()
    return True


def current_branch(folder: Path) -> str | None:
    """The branch checked out in `folder`; None if detached or not a repository."""
    found = git_dir(folder)
    if found is None:
        return None
    try:
        head = (found / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return head.removeprefix(HEAD_BRANCH_PREFIX) if head.startswith(HEAD_BRANCH_PREFIX) else None


def run_git(
    folder: Path,
    *args: str,
    env: Mapping[str, str] | None = None,
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> str:
    """Git's standard output. Raises `GitError` with what it said if it fails or cannot run.
    `env` is added to the app's own environment."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed subcommands, no shell
            ["git", *args],  # noqa: S607 - git from PATH, as a shell would find it
            cwd=folder,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=NO_WINDOW,
            check=False,
            env={**os.environ, **env} if env else None,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {args[0]} could not run: {exc}") from exc
    if done.returncode != 0:
        said = (done.stderr or done.stdout or "").strip()
        raise GitError(said or f"git {args[0]} exited {done.returncode}")
    return done.stdout


def has_commits(folder: Path) -> bool:
    """Whether HEAD exists. A worktree is cut from a commit, so an empty repository has
    nothing to cut one from."""
    try:
        run_git(folder, "rev-parse", "--verify", "--quiet", "HEAD")
    except GitError:
        return False
    return True


def contains_commit(folder: Path, commit: str, within: str = "HEAD") -> bool:
    """Whether `within`, a commit of `folder`'s or its HEAD, has `commit` in its history.
    False for a commit not fetched yet, and for anything that is not a hash: it arrives
    from GitHub or a file and goes on a command line, where a leading `-` would be read as
    an option."""
    if not COMMIT_HASH.fullmatch(commit):
        return False
    if within != "HEAD" and not COMMIT_HASH.fullmatch(within):
        return False
    try:
        run_git(folder, "merge-base", "--is-ancestor", commit, within)
    except GitError:
        return False
    return True


def parse_worktrees(porcelain: str) -> dict[str, Path]:
    """`git worktree list --porcelain` as branch to path. Detached trees have no branch."""
    trees: dict[str, Path] = {}
    path: Path | None = None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line.startswith("branch refs/heads/") and path is not None:
            trees[line.removeprefix("branch refs/heads/")] = path
    return trees


def worktrees(repository: Path) -> dict[str, Path]:
    """Every branch checked out somewhere, with where. Empty if git cannot say."""
    try:
        return parse_worktrees(run_git(repository, "worktree", "list", "--porcelain"))
    except GitError:
        return {}


# What `claude -w` names a worktree's branch, after the worktree's own name.
WORKTREE_BRANCH_PREFIX = "worktree-"
DEFAULT_BRANCH_REF = "origin/HEAD"
LOCK_REASON = "agent-terminal tab"


def worktree_base(repository: Path) -> str:
    """What a new worktree starts from: the default branch as origin last said it, as
    Claude Code starts its own, else the checkout's HEAD for a repository with no origin."""
    try:
        run_git(repository, "rev-parse", "--verify", "--quiet", DEFAULT_BRANCH_REF)
    except GitError:
        return "HEAD"
    return DEFAULT_BRANCH_REF


def add_worktree(repository: Path, name: str) -> Path:
    """Cut a worktree as `claude -w` lays its own out: `.claude/worktrees/<name>` on a new
    branch `worktree-<name>`, so whatever lists and removes Claude's (devkit's
    `agent-worktree.py`) treats it as one of them. Raises `GitError` with git's words.

    Locked, as Claude's are while in use: devkit's reaper otherwise takes a clean tree
    with no Claude session in it, even from under an open tab."""
    tree = repository / WORKTREES_DIR / name
    branch = ("-b", WORKTREE_BRANCH_PREFIX + name)
    lock = ("--lock", "--reason", LOCK_REASON)
    run_git(repository, "worktree", "add", *lock, *branch, str(tree), worktree_base(repository))
    return tree


def unlock_worktree(repository: Path, tree: Path) -> None:
    """Let `tree` be removed again. Raises `GitError`, as for one not locked."""
    run_git(repository, "worktree", "unlock", str(tree))


def commit_everything(folder: Path) -> None:
    """Make `folder` a repository a worktree can be cut from: `git init` if it is not one,
    then a first commit of what is there. Raises `GitError`, as it can for want of a
    configured identity."""
    if git_dir(folder) is None:
        run_git(folder, "init")
    run_git(folder, "add", "--all")
    run_git(folder, "commit", "--allow-empty", "--message", FIRST_COMMIT_MESSAGE)
