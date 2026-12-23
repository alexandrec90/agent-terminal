"""The acceptance check's reading of whether clicked hyperlinks opened
(`checks/terminal_links.py`)."""

import asyncio
import datetime as dt
import importlib.util
import logging
from pathlib import Path

import pytest

from agent_terminal.desktop import Desktop, DesktopRequests
from agent_terminal.settings import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "terminal_links.py"
spec = importlib.util.spec_from_file_location("terminal_links_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 23, 12, 0)


def line(opened: str, day: str = "2026-12-22") -> str:
    return (
        f"{day} 10:00:00,123 INFO agent_terminal.desktop: "
        f"hyperlink clicked in a tab, opened: {opened}\n"
    )


def values(*lines: str) -> dict[str, int]:
    return {name: int(value) for name, value in (r.split(" = ") for r in check.report(lines, NOW))}


def test_each_click_is_counted_and_the_failed_ones_apart():
    found = values(line("yes"), line("no"), line("yes"))
    assert found == {"hyperlinks_clicked": 3, "hyperlinks_not_opened": 1}


def test_old_lines_and_other_lines_are_passed_over():
    found = values(line("no", day="2026-11-01"), "Traceback (most recent call)\n")
    assert set(found.values()) == {0}


def test_main_reads_the_log(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    now = dt.datetime.now().strftime("%Y-%m-%d")
    log.write_text(line("no", day=now).replace("10:00:00", "23:59:59"), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "hyperlinks_not_opened = 1" in capsys.readouterr().out


def test_main_counts_nothing_without_a_log(tmp_path, capsys):
    assert check.main([str(tmp_path / "missing.log")]) == 0
    assert "hyperlinks_clicked = 0" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("hyperlink", "opened", "expected"),
    [(True, True, ["yes"]), (True, False, ["no"]), (False, True, [])],
)
def test_the_app_logs_a_hyperlink_as_the_check_reads_it(
    tmp_path, caplog, hyperlink, opened, expected
):
    """An address printed as plain text always opened, so only hyperlinks are counted."""

    async def body() -> None:
        settings = Settings(claude_config_file=tmp_path / "claude.json", codex_home=tmp_path)
        desktop = Desktop(open_url=lambda _url: opened)
        loop = asyncio.get_running_loop()
        requests = DesktopRequests(settings, lambda _message: None, loop, desktop)
        message = {"url": "https://example.com/private", "hyperlink": hyperlink}
        await requests.handlers()["open_url"](message)

    with caplog.at_level(logging.INFO, logger="agent_terminal.desktop"):
        asyncio.run(body())
    logged = [
        f"2026-12-22 10:00:00,123 {record.levelname} {record.name}: {record.getMessage()}"
        for record in caplog.records
        if record.name == "agent_terminal.desktop"
    ]
    assert check.clicks(logged, NOW - check.WINDOW) == expected
    assert "private" not in "".join(logged)
