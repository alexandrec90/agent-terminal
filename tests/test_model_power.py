"""Turning this PC's model on and off. No real router, server, task or prompt is touched."""

from __future__ import annotations

import asyncio
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from agent_terminal.elevate import DeclinedError
from agent_terminal.local_models import Reply
from agent_terminal.model_power import (
    MODEL_LINE,
    START_LIMIT_SECONDS,
    ModelPower,
    Server,
    is_this_pc,
    own_server,
    read_state,
    switch_script,
)
from agent_terminal.settings import Settings

SERVER = Server("main", "http://127.0.0.1:8082", 8082)
CHAIN: list[Any] = [
    {"name": "main", "url": "http://127.0.0.1:8082", "provider": "local"},
    {"name": "fallback", "url": "http://100.85.0.1:8081", "provider": "local"},
    {"name": "placeholder", "url": "", "provider": "placeholder"},
]


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError("refused"))


class Rig:
    """The switch, with a router and a server that answer as told."""

    def __init__(self, tmp_path: Path) -> None:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        (run_dir / "main.ps1").write_text("", encoding="utf-8")
        self.sent: list[dict[str, Any]] = []
        self.told = asyncio.Event()
        self.scripts: list[str] = []
        self.result: int | Exception = 0
        self.router: bytes | Exception = json.dumps({"endpoints": {"chat": CHAIN}}).encode()
        self.health: int | Exception = refused()
        self.now = 0.0
        self.power = ModelPower(
            Settings(local_clients_dir=tmp_path / "clients", local_router_url="http://router"),
            self.emit,
            asyncio.get_running_loop(),
            elevated=self.elevated,
            get=self.get,
            clock=lambda: self.now,
        )

    def emit(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        self.told.set()

    def elevated(self, script: str) -> int:
        self.scripts.append(script)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def get(self, url: str, _timeout: float) -> Reply:
        answer = self.router if url == "http://router/router/status" else self.health
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, {}, b"") if isinstance(answer, int) else Reply(200, {}, answer)

    async def switch(self, on: bool) -> None:
        await self.power.handlers()["model_switch"]({"type": "model_switch", "on": on})

    @property
    def state(self) -> str:
        return self.sent[-1]["state"]


def run(body):
    def wrapper(tmp_path):
        async def go():
            await body(Rig(tmp_path))

        asyncio.run(go())

    return wrapper


class TestOwnServer:
    def find(self, tmp_path: Path, chain: Any, launcher: str = "main") -> Server | None:
        (tmp_path / f"{launcher}.ps1").write_text("", encoding="utf-8")
        status = {"endpoints": {"chat": chain}}
        return own_server(status, "chat", tmp_path, lambda host: host == "127.0.0.1")

    def test_the_one_launched_here(self, tmp_path):
        assert self.find(tmp_path, CHAIN) == SERVER

    def test_one_on_another_pc_is_not(self, tmp_path):
        assert self.find(tmp_path, CHAIN, launcher="fallback") is None

    @pytest.mark.parametrize(
        "backend",
        [
            "junk",
            {"name": "main'; evil", "url": "http://127.0.0.1:8082", "provider": "local"},
            {"name": "main", "url": "http://127.0.0.1", "provider": "local"},
            {"name": "main", "url": "http://127.0.0.1:nope", "provider": "local"},
            {"name": "main", "url": "http://127.0.0.1:8082", "provider": "openai"},
        ],
    )
    def test_anything_else_is_passed_over(self, tmp_path, backend):
        assert self.find(tmp_path, [backend]) is None

    @pytest.mark.parametrize("status", [None, {}, {"endpoints": []}, {"endpoints": {"chat": 1}}])
    def test_a_status_that_does_not_say(self, tmp_path, status):
        assert own_server(status, "chat", tmp_path) is None


def test_this_pc_is_told_from_another():
    assert is_this_pc("127.0.0.1")
    assert not is_this_pc("192.0.2.1")  # reserved for documentation: nobody's


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (200, "on"),
        (503, "starting"),
        (404, "off"),
        (refused(), "off"),
        (ConnectionRefusedError(), "off"),
        (TimeoutError(), None),
        (urllib.error.URLError(TimeoutError()), None),
    ],
)
def test_the_servers_health_is_its_state(answer, state):
    def get(url: str, _timeout: float) -> Reply:
        assert url == "http://127.0.0.1:8082/health"
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, {}, b"")

    assert read_state(SERVER, get) == state


def test_the_scripts_name_the_task_and_only_this_servers_port():
    assert "Start-ScheduledTask -TaskName 'offline-ai-main'" in switch_script(SERVER, True)
    stop = switch_script(SERVER, False)
    assert "Stop-ScheduledTask -TaskName 'offline-ai-main'" in stop
    assert "--port 8082(\\s|$)" in stop


@run
async def test_turned_on_it_is_starting_until_it_answers(rig):
    await rig.power.refresh()
    assert rig.sent == [
        {"type": "model_power", "available": True, "state": "off", "busy": False, "error": ""}
    ]
    await rig.switch(True)
    assert len(rig.scripts) == 1
    assert rig.sent[1]["busy"] is True
    assert (rig.state, rig.sent[-1]["busy"]) == ("starting", False)
    rig.health = 503
    await rig.power.refresh()
    assert rig.state == "starting"
    rig.health = 200
    await rig.power.refresh()
    assert rig.state == "on"

    # Off again, which is no longer read as on its way up.
    rig.health = refused()
    await rig.switch(False)
    assert "Stop-ScheduledTask" in rig.scripts[1]
    assert rig.state == "off"


@run
async def test_turned_off_while_loading_it_is_off(rig):
    await rig.power.refresh()
    await rig.switch(True)
    await rig.switch(False)
    assert rig.state == "off"


@run
async def test_one_that_never_loads_says_where_its_logs_are(rig):
    await rig.power.refresh()
    await rig.switch(True)
    rig.now = START_LIMIT_SECONDS + 1
    await rig.power.refresh()
    assert rig.state == "off"
    assert "did not load" in rig.sent[-1]["error"]


@pytest.mark.parametrize(
    ("result", "said"),
    [
        (DeclinedError(), "not given permission"),
        (OSError("no shell"), "no shell"),
        (1, "could not start offline-ai-main"),
    ],
)
def test_a_start_that_failed_says_so_and_stays_off(tmp_path, result, said):
    async def body(rig: Rig) -> None:
        rig.result = result
        await rig.power.refresh()
        await rig.switch(True)
        assert (rig.state, rig.sent[-1]["busy"]) == ("off", False)
        assert said in rig.sent[-1]["error"]

    run(body)(tmp_path)


@run
async def test_a_server_too_busy_to_say_keeps_its_state(rig):
    rig.health = 200
    await rig.power.refresh()
    rig.health = TimeoutError()
    await rig.power.refresh()
    assert rig.state == "on"
    assert len(rig.sent) == 1


@pytest.mark.parametrize("router", [refused(), b"not json", b"{}"])
def test_with_no_model_here_there_is_nothing_to_switch(tmp_path, router):
    async def body(rig: Rig) -> None:
        rig.router = router
        await rig.power.refresh()
        assert rig.sent[-1]["available"] is False
        await rig.switch(True)
        assert rig.scripts == []

    run(body)(tmp_path)


def test_what_the_page_is_told_is_logged(tmp_path, caplog):
    async def go() -> None:
        rig = Rig(tmp_path)
        await rig.power.handlers()["model_power"]({})
        await asyncio.wait_for(rig.told.wait(), timeout=10)
        rig.power.stop()

    with caplog.at_level("INFO"):
        asyncio.run(go())
    assert MODEL_LINE % "off" in caplog.messages


@run
async def test_a_reloaded_page_is_told_again(rig):
    ask = rig.power.handlers()["model_power"]
    await ask({})
    await asyncio.wait_for(rig.told.wait(), timeout=10)
    await ask({})
    assert len(rig.sent) == 2
    assert rig.sent[0] == rig.sent[1]
    rig.power.stop()
