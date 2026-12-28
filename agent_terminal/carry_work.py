"""A worktree's work as one git commit, uncommitted and untracked files included, and that
commit put back on another PC as it was: the commits on the branch, the rest uncommitted.

The commit is made beside the branch, through an index of its own, so neither the tree nor
what is staged in it changes. What git ignores (`.env`, build output) is not in it. Which
changes were staged is not kept: they come back unstaged.

Nothing here overwrites work it cannot account for: `restore` raises `Diverged` for a
tree that holds anything but what this PC last saved or took. Blocking: git.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from agent_terminal import gitinfo
from agent_terminal.gitinfo import GitError, run_git

# A first capture hashes every changed file, and a restore writes a whole checkout.
WORK_TIMEOUT_SECONDS = 300
MESSAGE = "agent-terminal: uncommitted work"
# Fixed, so the same files on the same commit are the same hash wherever they are read:
# that is how a tree is known not to have changed.
STAMP = "2000-01-01T00:00:00+0000"
IDENTITY = {
    f"GIT_{who}_{what}": value
    for who in ("AUTHOR", "COMMITTER")
    for what, value in (
        ("NAME", "agent-terminal"),
        ("EMAIL", "agent-terminal@localhost"),
        ("DATE", STAMP),
    )
}


class Diverged(Exception):
    """This PC has work of its own where the other PC's would go."""


@dataclass(frozen=True)
class Work:
    """What a worktree holds. `commit` is `head` itself when nothing is uncommitted."""

    branch: str | None
    head: str
    commit: str


def _git(folder: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return run_git(folder, *args, env=env, timeout=WORK_TIMEOUT_SECONDS).strip()


def carry_ref(session_id: str) -> str:
    """Where a session's captured work is kept from git's own clean-up."""
    return f"refs/agent-terminal/carry/{session_id}"


def before_ref(session_id: str) -> str:
    """What a tree held before another PC's work replaced it, should anyone want it."""
    return f"refs/agent-terminal/before/{session_id}"


def capture(folder: Path) -> Work:
    """The work in `folder` now. Raises `GitError`, as for a folder with no commit."""
    # In one call, as starting git costs more than any of the three.
    said = _git(folder, "rev-parse", "HEAD", "HEAD^{tree}", "--git-path", "index")
    head, committed, index_path = said.splitlines()
    index = Path(folder, index_path)
    with tempfile.TemporaryDirectory(prefix="agent-terminal-") as scratch:
        # A copy of the real index: it knows which files have not changed, so only the
        # others are read.
        own = Path(scratch) / "index"
        if index.is_file():
            shutil.copyfile(index, own)
        env = {"GIT_INDEX_FILE": str(own)}
        _git(folder, "add", "--all", env=env)
        tree = _git(folder, "write-tree", env=env)
    commit = head
    if tree != committed:
        commit = _git(folder, "commit-tree", tree, "-p", head, "-m", MESSAGE, env=IDENTITY)
    return Work(gitinfo.current_branch(folder), head, commit)


def bundle(folder: Path, session_id: str, work: Work, target: Path) -> bool:
    """Write what origin's default branch lacks of `work` to `target`. False, with nothing
    written, when it lacks nothing."""
    base = gitinfo.worktree_base(folder)
    known = ["--not", base] if base != "HEAD" else []
    if known and _git(folder, "rev-list", "--count", work.commit, *known) == "0":
        return False
    ref = carry_ref(session_id)
    _git(folder, "update-ref", ref, work.commit)
    _git(folder, "bundle", "create", str(target), ref, *known)
    return True


def _has(repository: Path, commit: str) -> bool:
    try:
        run_git(repository, "cat-file", "-e", f"{commit}^{{commit}}")
    except GitError:
        return False
    return True


def fetch(repository: Path, session_id: str, work: Work, bundled: Path | None) -> None:
    """Bring `work`'s commits into `repository`, from origin and then the bundle, which
    holds only what origin's default branch did not. Raises `GitError`."""
    if not _has(repository, work.commit) and _git(repository, "remote"):
        _git(repository, "fetch", "--quiet", "origin")
    if bundled is not None and not _has(repository, work.commit):
        ref = carry_ref(session_id)
        _git(repository, "fetch", "--quiet", "--no-tags", str(bundled), f"+{ref}:{ref}")
    if not _has(repository, work.commit):
        raise GitError(f"commit {work.commit[:10]} is not in this PC's copy of the repository")


def _is_ancestor(repository: Path, commit: str, of: str) -> bool:
    return gitinfo.contains_commit(repository, commit, of)


def _claim_branch(repository: Path, folder: Path, work: Work, known: str | None) -> list[str]:
    """The checkout arguments that put `folder` on the work's branch. Raises `Diverged` if
    the branch is checked out elsewhere, or has commits here that moving it would drop:
    any neither in the work nor in what this PC last saved."""
    if work.branch is None:
        return ["--detach"]
    holder = gitinfo.worktrees(repository).get(work.branch)
    if holder is not None and holder.resolve() != folder.resolve():
        raise Diverged(f"branch {work.branch} is checked out in {holder}")
    try:
        tip = _git(repository, "rev-parse", "--verify", "--quiet", f"refs/heads/{work.branch}")
    except GitError:
        return ["-B", work.branch]
    saved = known is not None and _is_ancestor(repository, tip, known)
    if not saved and not _is_ancestor(repository, tip, work.head):
        raise Diverged(f"branch {work.branch} has other commits on this PC")
    return ["-B", work.branch]


def _put(folder: Path, commit: str, head: str) -> None:
    """Make the folder's files `commit`'s, leaving what git ignores, on `head`."""
    # Everything untracked goes into the index first, as `read-tree` removes only what the
    # index names.
    _git(folder, "add", "--all")
    _git(folder, "read-tree", "--reset", "-u", commit)
    _git(folder, "reset", "--quiet", head)


def _replace(
    repository: Path, folder: Path, session_id: str, work: Work, known: str | None
) -> None:
    """Move a worktree that stands here on to `work`."""
    mine = capture(folder)
    if mine == work:
        return
    untouched = mine.commit == mine.head and _is_ancestor(repository, mine.head, work.head)
    if mine.commit != known and not untouched:
        raise Diverged(f"{folder} has changes of its own")
    moves = mine.branch != work.branch
    checkout = _claim_branch(repository, folder, work, known) if moves else []
    _git(repository, "update-ref", before_ref(session_id), mine.commit)
    if checkout:
        # Takes the branch's name to the commit already checked out: no file moves.
        _git(folder, "checkout", "--quiet", *checkout)
    try:
        _put(folder, work.commit, work.head)
    except GitError:
        # Such as a file some program holds open: back to what was there.
        _put(folder, mine.commit, mine.head)
        raise


def _forget(repository: Path, folder: Path) -> None:
    """Drop git's record of a worktree whose folder has gone, which holds its branch."""
    with contextlib.suppress(OSError):
        folder.rmdir()  # only ever empty: Windows keeps the folder a program stood in
    with contextlib.suppress(GitError):
        # Twice, as the record may be locked. Refused where there is no such record.
        _git(repository, "worktree", "remove", "--force", "--force", str(folder))


def restore(
    repository: Path, folder: Path, session_id: str, work: Work, known: str | None = None
) -> bool:
    """Make `folder` hold `work`, already fetched, cutting the worktree if it is not there.
    `known` is the commit this PC last saved or took there. Returns whether it was cut.
    Raises `Diverged`, or `GitError` with git's words."""
    if gitinfo.folder_stands(folder):
        _replace(repository, folder, session_id, work, known)
        return False
    if folder.is_dir() and any(folder.iterdir()):
        raise Diverged(f"{folder} is there, and is not a worktree")
    checkout = _claim_branch(repository, folder, work, known)
    _forget(repository, folder)
    lock = ("--lock", "--reason", gitinfo.LOCK_REASON)
    _git(repository, "worktree", "add", *lock, *checkout, str(folder), work.head)
    if work.commit != work.head:
        _put(folder, work.commit, work.head)
    return True
