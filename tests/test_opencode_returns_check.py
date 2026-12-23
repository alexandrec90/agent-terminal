"""The acceptance check's reading of which conversation each OpenCode tab came back on
(`checks/opencode_returns.py`)."""

import contextlib
import datetime as dt
import importlib.util
import sqlite3
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "opencode_returns.py"
spec = importlib.util.spec_from_file_location("opencode_returns_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 20, 12, 0)
TREE = "C:\\repo\\.claude\\worktrees\\local-1"
BEFORE = dt.datetime(2026, 12, 1)
HELD = [
    check.Session("ses_own", check.comparable(TREE), BEFORE),
    check.Session("ses_main", "c:/repo", BEFORE),
]


def line(session: str, folder: str = TREE, day: str = "2026-12-19") -> str:
    return (
        f"{day} 10:00:00,123 INFO agent_terminal.opencode: "
        f"opencode came back in {folder} on session {session}\n"
    )


def values(*lines: str, held=HELD) -> tuple[int, int]:
    returns, lost = check.report(lines, held, NOW)
    return int(returns.split(" = ")[1]), int(lost.split(" = ")[1])


def test_a_tab_on_its_own_conversation_is_not_lost():
    assert values(line("ses_own")) == (1, 0)


def test_another_folders_conversation_or_none_is_a_loss():
    assert values(line("ses_main"), line("none"), line("last")) == (3, 3)


def test_a_folder_that_held_no_conversation_yet_is_not_counted():
    later = [check.Session("ses_own", check.comparable(TREE), NOW)]
    assert values(line("none"), held=later) == (0, 0)
    assert values(line("none", folder="C:\\other")) == (0, 0)


def test_old_lines_and_other_lines_are_passed_over():
    assert values(line("none", day="2026-11-01"), "Traceback (most recent call)\n") == (0, 0)


def test_main_reads_the_log_and_the_database(tmp_path, capsys):
    database = tmp_path / "opencode.db"
    with contextlib.closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE session (id, directory, parent_id, time_created)")
        connection.executemany(
            "INSERT INTO session VALUES (?, ?, ?, ?)",
            [("ses_own", TREE.replace("\\", "/"), None, 0), ("ses_sub", TREE, "ses_own", 0)],
        )
    log = tmp_path / "agent-terminal.log"
    today = dt.datetime.now().strftime("%Y-%m-%d")
    yesterday = (dt.datetime.now() - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    log.write_text(line("ses_own", day=yesterday) + line("ses_sub", day=today), encoding="utf-8")
    assert check.main([str(log), str(database)]) == 0
    out = capsys.readouterr().out
    assert "opencode_returns = 2" in out
    assert "lost_conversations = 1" in out


def test_main_counts_nothing_without_files(tmp_path, capsys):
    assert check.main([str(tmp_path / "missing.log"), str(tmp_path / "missing.db")]) == 0
    assert "opencode_returns = 0" in capsys.readouterr().out


def test_the_switch_is_on_once_opencode_has_a_database(tmp_path, capsys):
    database = tmp_path / "opencode.db"
    check.main(["--switch", str(database)])
    database.touch()
    check.main(["--switch", str(database)])
    assert capsys.readouterr().out.split("\n")[:2] == ["on = 0", "on = 1"]


def test_the_app_writes_the_line_the_check_reads():
    # The check reads the app's own log line: a rewording on either side breaks it.
    source = (SCRIPT.parents[1] / "agent_terminal" / "opencode.py").read_text(encoding="utf-8")
    logged = "opencode came back in %s on session %s"
    assert logged in source
    sample = f"2026-12-19 10:00:00,123 INFO agent_terminal.opencode: {logged % (TREE, 'ses_own')}"
    assert check.LINE.match(sample)
