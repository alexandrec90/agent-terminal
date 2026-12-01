"""The window driver's own logic: no window, so no `ci_e2e` marker."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from driver import LOG_TAIL_LINES, Window, no_window, tail, truthy


class Page:
    """A DevTools socket whose page answers each evaluation with the next of `seen`."""

    def __init__(self, *seen: dict[str, Any]) -> None:
        self.seen = list(seen)
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    async def receive_json(self) -> dict[str, Any]:
        value = self.seen.pop(0)
        return {"id": self.sent[-1]["id"], "result": {"result": {"value": value}}}


def test_truthy_asks_the_page_and_keeps_the_value():
    wrapped = truthy("document.querySelector('#x')")
    assert "!!value" in wrapped
    assert "(document.querySelector('#x'))" in wrapped


def test_wait_takes_an_element_for_found_though_it_comes_back_empty():
    """An element returns by value as `{}`; judged in Python, the wait never ended."""
    page = Page({"truthy": True, "value": {}})
    window = Window(page)
    assert asyncio.run(window.wait("document.body", "the body")) == {}
    assert "!!value" in page.sent[0]["params"]["expression"]


def test_wait_polls_until_the_page_finds_it_true(monkeypatch):
    monkeypatch.setattr("driver.POLL_SECONDS", 0)
    page = Page({"truthy": False, "value": 0}, {"truthy": True, "value": 3})
    assert asyncio.run(Window(page).wait("n", "n")) == 3


def test_wait_gives_up_naming_what_it_waited_for(monkeypatch):
    monkeypatch.setattr("driver.WAIT_SECONDS", 0)
    with pytest.raises(AssertionError, match="timed out waiting for the list: n"):
        asyncio.run(Window(Page()).wait("n", "the list"))


def test_no_window_names_what_the_port_said_and_each_logs_tail(tmp_path):
    log = tmp_path / "agent-terminal.log"
    log.write_text("".join(f"line {n}\n" for n in range(LOG_TAIL_LINES + 5)), encoding="utf-8")
    output = tmp_path / "app-output.log"
    output.write_text("renderer failed\n", encoding="utf-8")
    message = no_window("the window never appeared", "[]", [log, output], "no tasks")
    assert message.startswith("the window never appeared\n")
    assert "the debugging port answered: []" in message
    assert "WebView2 processes:\nno tasks" in message
    assert f"line {LOG_TAIL_LINES + 4}" in message
    assert "line 4\n" not in message, "only the tail is kept"
    assert message.endswith(f"{output}:\nrenderer failed")


def test_no_window_leaves_out_processes_it_was_not_given(tmp_path):
    assert "WebView2" not in no_window("x", "y", [])


def test_a_missing_log_says_why_it_has_no_tail(tmp_path):
    assert tail(tmp_path / "missing.log").startswith("(unreadable:")


def test_an_empty_log_says_so(tmp_path):
    log = tmp_path / "agent-terminal.log"
    log.write_text("", encoding="utf-8")
    assert tail(log) == "(empty)"
