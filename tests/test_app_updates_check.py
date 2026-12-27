"""The acceptance check's reading of the app's log (`checks/app_updates.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

from agent_terminal import relaunch

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "app_updates.py"
spec = importlib.util.spec_from_file_location("app_updates_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 24, 12, 0)
# As the real failure was logged on 2026-12-24.
REFUSED = (
    "update failed: Resolved 49 packages in 1ms",
    "Prepared 1 package in 3.21s\n",
    r"error: failed to remove file `C:\at\.venv\Scripts\agent-terminal.exe`: The process "
    "cannot access the file because it is being used by another process. (os error 32)\n",
)


def line(message: str, day: str = "2026-12-24") -> str:
    return f"{day} 04:07:27,332 INFO relaunch: {message}\n"


def updates(*lines: str) -> tuple[int, int, int]:
    """`(worked, failed, blocked by a file in use)`."""
    ended, *found = (int(row.split(" = ")[1]) for row in check.report(lines, NOW))
    worked, failed, blocked = found
    assert ended == worked + failed
    return worked, failed, blocked


def test_an_update_that_worked_is_counted():
    assert updates(line(check.STARTED), line("update done: aaa → bbb")) == (1, 0, 0)


def test_one_stopped_by_a_file_in_use_is_counted_once():
    first, *rest = REFUSED
    assert updates(line(check.STARTED), line(first), *rest) == (0, 1, 1)


def test_one_that_failed_for_another_reason_is_a_failure_too():
    failed = line("update failed: fatal: Not possible to fast-forward, aborting.")
    assert updates(line(check.STARTED), failed) == (0, 1, 0)


def test_an_app_that_never_exited_is_a_failed_update():
    """Nothing is updated and no window comes back."""
    assert updates(line("the app did not exit in 60s; not starting another")) == (0, 1, 0)


def test_an_update_that_never_ended_is_a_failure_once_it_has_had_its_time():
    begun = line(check.STARTED)
    assert updates(begun) == (0, 1, 0)
    assert updates(begun, begun, line("update done: now running bbb")) == (1, 1, 0)
    assert updates(begun.replace("04:07", "11:59")) == (0, 0, 0)


def test_an_update_by_a_helper_without_the_fix_is_not_counted():
    first, *rest = REFUSED
    assert updates(line(first), *rest) == (0, 0, 0)


def test_old_updates_are_passed_over():
    old = "2026-11-01"
    first, *rest = REFUSED
    assert updates(line(check.STARTED, old), line(first, old), *rest) == (0, 0, 0)


def test_the_check_reads_the_words_the_helper_logs(tmp_path, monkeypatch, caplog):
    assert relaunch.UPDATING == check.STARTED
    monkeypatch.setattr(relaunch, "wait_for_exit", lambda _lock: False)
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    assert relaunch.main(["--checkout", str(tmp_path)]) == 1
    assert [m for m in caplog.messages if m.startswith(check.STAYED)]


def test_main_reads_the_log(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    log.write_text(line(check.STARTED) + line("update done: now running bbb"), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "updates = 1",
        "updates_that_worked = 1",
        "updates_that_failed = 0",
        "updates_blocked_by_a_file_in_use = 0",
    ]
