"""The window driver's own logic: no window, so no `ci_e2e` marker."""

from __future__ import annotations

import asyncio
import tempfile
from typing import Any

import pytest
from driver import (
    LOG_TAIL_LINES,
    PAGE_FACTS,
    WAIT_SECONDS,
    App,
    DevToolsError,
    SHELL,
    FirstLaunch,
    Window,
    claude_home,
    missing_shell,
    no_window,
    tail,
    truthy,
)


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


def test_the_shell_checked_is_the_one_the_app_starts():
    assert SHELL == "pwsh"


def test_a_machine_with_the_shell_has_nothing_missing():
    assert missing_shell(lambda name: f"C:\\bin\\{name}.exe") == ""


def test_a_machine_without_the_shell_is_told_what_to_install():
    """07a58864: with no PowerShell 7, 31 tests each timed out on a tab that exited."""
    asked = []
    missing = missing_shell(lambda name: asked.append(name))
    assert asked == ["pwsh"]
    assert missing.startswith("pwsh is not on PATH")
    assert "winget install Microsoft.PowerShell" in missing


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


class Reloading(Page):
    """A page DevTools refuses to evaluate in `refusals` times, as between documents."""

    def __init__(self, refusals: int, *seen: dict[str, Any]) -> None:
        super().__init__(*seen)
        self.refusals = refusals

    async def receive_json(self) -> dict[str, Any]:
        if self.refusals:
            self.refusals -= 1
            return {"id": self.sent[-1]["id"], "error": {"message": "context was destroyed"}}
        return await super().receive_json()


def test_wait_asks_again_while_the_page_changes_document(monkeypatch):
    monkeypatch.setattr("driver.POLL_SECONDS", 0)
    page = Reloading(2, {"truthy": True, "value": 1})
    assert asyncio.run(Window(page).wait("n", "n")) == 1
    assert len(page.sent) == 3


def test_wait_that_times_out_refused_says_what_refused_it(monkeypatch):
    monkeypatch.setattr("driver.POLL_SECONDS", 0)
    monkeypatch.setattr("driver.WAIT_SECONDS", 0.05)
    with pytest.raises(AssertionError, match=r"last refused: Runtime\.evaluate: .*destroyed"):
        asyncio.run(Window(Reloading(10**6)).wait("n", "the page"))


def test_a_script_that_throws_is_not_taken_for_a_page_between_documents():
    class Throwing(Page):
        async def receive_json(self) -> dict[str, Any]:
            return {"id": self.sent[-1]["id"], "result": {"exceptionDetails": {"text": "boom"}}}

    with pytest.raises(RuntimeError, match="boom") as raised:
        asyncio.run(Window(Throwing()).wait("n", "n"))
    assert not isinstance(raised.value, DevToolsError)


def test_block_urls_blocks_uncached_and_an_empty_list_lifts_it():
    page = Page({}, {}, {}, {}, {}, {})
    window = Window(page)
    asyncio.run(window.block_urls(["*vendor/xterm.js"]))
    asyncio.run(window.block_urls([]))
    calls = [(m["method"], m["params"]) for m in page.sent]
    assert calls == [
        ("Network.enable", {}),
        ("Network.setCacheDisabled", {"cacheDisabled": True}),
        ("Network.setBlockedURLs", {"urls": ["*vendor/xterm.js"]}),
        ("Network.enable", {}),
        ("Network.setCacheDisabled", {"cacheDisabled": False}),
        ("Network.setBlockedURLs", {"urls": []}),
    ]


def test_before_each_document_adds_the_script_to_every_new_document():
    page = Page({}, {})
    asyncio.run(Window(page).before_each_document("window.x = 1"))
    calls = [(m["method"], m["params"]) for m in page.sent]
    assert calls == [
        ("Page.enable", {}),
        ("Page.addScriptToEvaluateOnNewDocument", {"source": "window.x = 1"}),
    ]


def test_page_facts_asks_the_page_what_it_loaded_and_counted():
    page = Page({"modulesRan": False})
    assert asyncio.run(Window(page).page_facts()) == "{'modulesRan': False}"
    expression = page.sent[0]["params"]["expression"]
    assert expression == PAGE_FACTS
    for fact in ("readyState", "__agentTerminal", "vendor-reloads", "getEntriesByType"):
        assert fact in expression


def test_page_facts_never_raises_in_place_of_the_failure_it_explains():
    assert "could not say" in asyncio.run(Window(Reloading(1)).page_facts())

    class Throwing(Page):
        async def receive_json(self) -> dict[str, Any]:
            return {"id": self.sent[-1]["id"], "result": {"exceptionDetails": {"text": "boom"}}}

    assert "boom" in asyncio.run(Window(Throwing()).page_facts())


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


def test_the_claude_home_is_outside_the_base_short_and_the_same_for_one_base(tmp_path):
    """A home inside the base spelled the base twice in a transcript's path: 265 to 290
    characters, past `MAX_PATH` on a PC without long paths enabled."""
    home = claude_home(tmp_path)
    assert tmp_path not in home.parents
    assert home == claude_home(tmp_path) != claude_home(tmp_path / "other")
    assert len(str(home)) <= len(tempfile.gettempdir()) + 20


def test_the_first_launch_of_a_run_gets_the_cold_start_and_every_later_one_the_wait():
    launch = FirstLaunch(cold=90)
    assert [launch.seconds(), launch.seconds(), launch.seconds()] == [
        90,
        WAIT_SECONDS,
        WAIT_SECONDS,
    ]


def test_a_cold_start_shorter_than_the_wait_never_shortens_the_first_launch():
    assert FirstLaunch(cold=1).seconds() == WAIT_SECONDS


def test_a_window_that_never_comes_spends_the_cold_start_once_and_says_how_long(
    tmp_path, monkeypatch
):
    """The first launch of the run failed on a34f92d at 25 s while WebView2 was still
    starting cold; a failed first launch must not hand its allowance to every later one."""

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("connection refused")

    monkeypatch.setattr("driver.LAUNCH", FirstLaunch(cold=0.3))
    monkeypatch.setattr("driver.WAIT_SECONDS", 0)
    monkeypatch.setattr("driver.renderers", lambda: "")
    monkeypatch.setattr("driver.urllib.request.urlopen", refused)
    app = App(tmp_path)
    with pytest.raises(AssertionError, match=r"^the window never appeared in 0\.3 s\n"):
        app._page_url()
    with pytest.raises(AssertionError, match=r"^the window never appeared in 0 s\n"):
        app._page_url()


def test_an_app_hands_its_claude_home_to_the_app_it_starts(tmp_path):
    app = App(tmp_path)
    assert app.claude_home == claude_home(tmp_path)
    assert app.env()["AGENT_TERMINAL_CLAUDE_HOME"] == str(app.claude_home)
