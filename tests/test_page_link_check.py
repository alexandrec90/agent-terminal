"""The acceptance checks' reading of the app's log (`checks/page_link.py`)."""

import datetime as dt
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "page_link.py"
spec = importlib.util.spec_from_file_location("page_link_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 18, 12, 0)


def line(time: str, message: str, day: str = "2026-12-17") -> str:
    return f"{day} {time},123 INFO agent_terminal.page_link: {message}\n"


def values(*lines: str) -> dict[str, int]:
    return {
        name: int(value) for name, value in (r.split(" = ") for r in check.report(lines, NOW))
    }


def test_a_connection_that_came_back_is_a_recovered_drop():
    found = values(
        line("12:37:40", "page disconnected"), line("15:51:04", "page reconnected after 0.3 s")
    )
    assert (found["page_drops"], found["page_drops_not_recovered"]) == (1, 0)


def test_one_that_stayed_down_until_the_app_was_restarted_is_not_recovered():
    found = values(line("15:51:04", "page disconnected"), line("16:29:09", "app closing"))
    assert (found["page_drops"], found["page_drops_not_recovered"]) == (1, 1)


def test_one_still_down_is_not_recovered():
    assert values(line("15:51:04", "page disconnected"))["page_drops_not_recovered"] == 1


def test_closing_the_window_is_not_a_drop():
    found = values(line("16:29:08", "page disconnected"), line("16:29:09", "app closing"))
    assert (found["page_drops"], found["page_drops_not_recovered"]) == (0, 0)


def test_the_slowest_start_is_reported():
    ready = "new session from a group: Start was ready after {} ms"
    found = values(line("10:00:00", ready.format(2)), line("11:00:00", ready.format(340)))
    assert (found["group_sessions_started"], found["slowest_start_ms"]) == (2, 340)


def test_old_lines_and_tracebacks_are_passed_over():
    found = values(
        line("10:00:00", "page disconnected", day="2026-11-01"), "Traceback (most recent call)\n"
    )
    assert set(found.values()) == {0}


def test_main_reads_the_log(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    log.write_text("", encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "page_drops = 0" in capsys.readouterr().out
