"""Which conversation an OpenCode tab takes up again (`agent_terminal/opencode.py`)."""

import contextlib
import logging
import sqlite3
from pathlib import Path

import pytest

from agent_terminal import opencode

# As OpenCode 1.19.6 records a folder on Windows: forward slashes.
TREE = "C:/repo/.claude/worktrees/local-1"


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """OpenCode's record: a worktree's conversation, then a newer one in the main folder."""
    path = tmp_path / "a folder" / "opencode.db"
    path.parent.mkdir()
    with contextlib.closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE session (id, directory, parent_id, time_updated, time_archived)"
        )
    add(path, "ses_tree", TREE, 10)
    add(path, "ses_main", "C:/repo", 20)
    return path


def add(path: Path, session_id: str, folder: str, updated: int, parent=None, archived=None) -> None:
    with contextlib.closing(sqlite3.connect(path)) as connection, connection:
        row = (session_id, folder, parent, updated, archived)
        connection.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)", row)


def test_a_newer_session_in_another_folder_is_passed_over(database):
    assert opencode.last_session(database, TREE) == "ses_tree"
    assert opencode.last_session(database, "C:/repo") == "ses_main"


def test_a_folder_is_the_same_however_it_is_written(database):
    assert opencode.last_session(database, "c:\\Repo\\.claude\\worktrees\\local-1\\") == "ses_tree"


def test_the_folders_newest_conversation_is_the_one(database):
    add(database, "ses_later", TREE, 30)
    assert opencode.last_session(database, TREE) == "ses_later"


def test_a_subagents_session_and_an_archived_one_are_not_conversations(database):
    add(database, "ses_sub", TREE, 30, parent="ses_tree")
    add(database, "ses_old", TREE, 40, archived=41)
    assert opencode.last_session(database, TREE) == "ses_tree"


def test_the_tab_is_opened_on_its_session_and_the_log_says_which(database, caplog):
    caplog.set_level(logging.INFO)
    assert opencode.resume_arguments(database, TREE) == ["--session", "ses_tree"]
    assert f"opencode came back in {TREE} on session ses_tree" in caplog.text


def test_a_folder_with_no_conversation_starts_afresh(database, caplog):
    caplog.set_level(logging.INFO)
    assert opencode.resume_arguments(database, "C:/repo/elsewhere") == []
    assert "on session none" in caplog.text


def test_without_a_record_it_is_left_to_opencode(tmp_path, caplog):
    missing = tmp_path / "opencode.db"
    assert opencode.resume_arguments(missing, TREE) == ["--continue"]
    assert not missing.exists()
    assert "could not read OpenCode's sessions" in caplog.text


def test_a_record_laid_out_otherwise_is_left_to_opencode(tmp_path):
    other = tmp_path / "opencode.db"
    with contextlib.closing(sqlite3.connect(other)) as connection, connection:
        connection.execute("CREATE TABLE session (id)")
    assert opencode.resume_arguments(other, TREE) == ["--continue"]
