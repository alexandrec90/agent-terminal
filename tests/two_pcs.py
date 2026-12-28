"""Two PCs that hold one project at one path, as the user's do, for the carrying tests.

Whichever is in use sits at `pc`, and the other is moved aside, so each finds its own
clone, conversations and data at the very paths the other one names.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

from agent_terminal.carry_store import FolderStore
from agent_terminal.prompts import claude_transcript_dir
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

DESK = "DESKTOP-ML5"
LAPTOP = "alex-pc"
SESSION = "11111111-2222-3333-4444-555555555555"


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True, text=True)  # noqa: S607 - fixed test commands
    return done.stdout.strip()


def identify(repository: Path) -> None:
    git(repository, "config", "user.email", "t@example.com")
    git(repository, "config", "user.name", "T")


@cache
def _built(base: Path) -> Path:
    origin = base / "origin"
    origin.mkdir()
    git(origin, "init", "--initial-branch", "main")
    identify(origin)
    (origin / "kept.txt").write_text("kept\n")
    (origin / "gone.txt").write_text("gone\n")
    (origin / ".gitignore").write_text(".env\n.claude/\n")
    git(origin, "add", "--all")
    git(origin, "commit", "--message", "first")
    git(base, "clone", str(origin), "clone")
    identify(base / "clone")
    return base / "clone"


def clone_to(target: Path, run: Path) -> Path:
    """A clone of one origin that every test shares and none writes to, kept in `run`, the
    folder pytest makes each test's own in. Copied, as each git process costs these tests
    more than the files do."""
    base = run / "o"
    base.mkdir(exist_ok=True)
    shutil.copytree(_built(base), target)
    return target


def said(text: str, **fields: str) -> str:
    return json.dumps({"type": "user", "message": {"content": text}, **fields}) + "\n"


class TwoPcs:
    """Starts at the desk, with a session in a worktree and a line said in it. `base` is
    kept short: Claude files a conversation under its folder's whole path, and the two
    together must stay inside Windows' 260 characters."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.pc = base / "pc"
        self.at = DESK
        for home in (self.pc, base / LAPTOP):
            clone_to(home / "repo", base.parent)
            (home / "c" / "projects").mkdir(parents=True)
            (home / "data").mkdir()
        self.store = FolderStore(base / "store")
        self.settings = Settings(
            projects_root=self.pc,
            data_dir=self.pc / "data",
            claude_home=self.pc / "c",
            claude_config_file=self.pc / "claude.json",
            codex_home=self.pc / "codex",
            gh_command=str(base / "no-gh"),
        )
        self.repo = self.pc / "repo"
        self.tree = self.repo / ".claude" / "worktrees" / "calm-otter"
        git(self.repo, "worktree", "add", "-b", "calm", str(self.tree), "origin/main")
        self.say("hello from the desk", cwd=str(self.tree))

    def go_to(self, machine: str) -> None:
        """Put the PC in use aside, and sit down at the other."""
        if machine == self.at:
            return
        self.pc.rename(self.base / self.at)
        (self.base / machine).rename(self.pc)
        self.at = machine

    def transcript(self, session_id: str = SESSION, tree: Path | None = None) -> Path:
        folder = claude_transcript_dir(self.settings.claude_home, tree or self.tree)
        return folder / f"{session_id}.jsonl"

    def say(self, text: str, **fields: str) -> None:
        path = self.transcript()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(said(text, sessionId=SESSION, **fields))

    def tab(self, tab_id: str = "t", **fields: Any) -> Tab:
        usual = Tab(
            id=tab_id,
            project="repo",
            project_path=str(self.repo),
            agent="claude",
            created_at=1.0,
            worktree=True,
            session_id=SESSION,
            cwd=str(self.tree),
            title="Otters",
        )
        return replace(usual, **fields)
