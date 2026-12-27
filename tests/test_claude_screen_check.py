"""The acceptance check's reading of which screen Claude tabs came up on
(`checks/claude_screen.py`)."""

import datetime as dt
import importlib.util
import json
from pathlib import Path

from agent_terminal.runner import SCREEN_LINE

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "claude_screen.py"
spec = importlib.util.spec_from_file_location("claude_screen_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = dt.datetime(2026, 12, 18, 12, 0)


def line(screen: str, day: str = "2026-12-17") -> str:
    # The app's own wording, so a rewording there breaks this.
    return f"{day} 10:00:00,123 INFO agent_terminal.runner: {SCREEN_LINE % ('ab12', screen)}\n"


def values(*lines: str) -> dict[str, int]:
    return {name: int(value) for name, value in (r.split(" = ") for r in check.report(lines, NOW))}


def test_each_start_is_counted_and_classic_ones_apart():
    found = values(line("fullscreen"), line("classic"), line("fullscreen"))
    assert (found["claude_starts"], found["classic_starts"]) == (3, 1)


def test_a_line_judged_before_the_screen_settled_is_not_read():
    early = line("classic").replace("settled on", "came up on")
    assert set(values(early).values()) == {0}


def test_old_lines_and_other_lines_are_passed_over():
    found = values(line("classic", day="2026-11-01"), "Traceback (most recent call)\n")
    assert set(found.values()) == {0}


def test_main_reads_the_log(tmp_path, capsys):
    log = tmp_path / "agent-terminal.log"
    log.write_text(line("classic"), encoding="utf-8")
    assert check.main([str(log)]) == 0
    assert "classic_starts = 1" in capsys.readouterr().out


def test_the_switch_is_on_while_the_settings_ask_for_fullscreen(tmp_path, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"tui": "fullscreen"}), encoding="utf-8")
    assert check.main(["--switch", str(settings)]) == 0
    assert capsys.readouterr().out.strip() == "on = 1"


def test_the_switch_is_off_for_the_classic_renderer(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"tui": "default"}), encoding="utf-8")
    assert not check.wants_fullscreen(settings)


def test_the_switch_is_off_without_readable_settings(tmp_path):
    assert not check.wants_fullscreen(tmp_path / "missing.json")
    broken = tmp_path / "settings.json"
    broken.write_text("{", encoding="utf-8")
    assert not check.wants_fullscreen(broken)
    broken.write_text("[]", encoding="utf-8")
    assert not check.wants_fullscreen(broken)
