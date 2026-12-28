"""Turning the local model on and off, on this PC or another. No real router, server, SSH or
offline-ai is touched."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from agent_terminal import model_power
from agent_terminal.local_models import Reply
from agent_terminal.model_power import (
    MODEL_LINE,
    ROLES_RETRY_SECONDS,
    ROLES_SCRIPT,
    SSH_PORT,
    START_LIMIT_SECONDS,
    ControlError,
    ModelPower,
    Network,
    Server,
    reaches,
    read_state,
    reason,
    run_script,
    switchable_server,
)
from agent_terminal.settings import Settings

STAND_IN = Path(__file__).parent / "e2e" / "fake_offline_ai.py"
spec = importlib.util.spec_from_file_location("fake_offline_ai", STAND_IN)
assert spec is not None and spec.loader is not None
offline_ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(offline_ai)

ROLES = {"main": "MODEL-PC"}
SERVER = Server("main", "http://100.64.0.1:8082", "100.64.0.1", 8082, "MODEL-PC")
CHAIN: list[Any] = [
    {"name": "main", "url": "http://100.64.0.1:8082", "provider": "local"},
    {"name": "fallback", "url": "http://100.64.0.3:8081", "provider": "local"},
    {"name": "placeholder", "url": "", "provider": "placeholder"},
]


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError("refused"))


class Rig:
    """The switch, with a router, a server and an offline-ai that answer as told."""

    def __init__(self, tmp_path: Path) -> None:
        self.models = tmp_path / "models.toml"
        self.models.write_text("", encoding="utf-8")
        self.sent: list[dict[str, Any]] = []
        self.told = asyncio.Event()
        self.asked_roles = 0
        self.roles: str | Exception = json.dumps(ROLES)
        self.commands: list[list[str]] = []
        self.result: Exception | None = None
        self.router: bytes | Exception = json.dumps({"endpoints": {"chat": CHAIN}}).encode()
        self.health: int | Exception = refused()
        self.open_ports: set[int] = set()
        self.now = 0.0
        self.power = ModelPower(
            Settings(
                local_clients_dir=tmp_path / "store" / "clients",
                local_router_url="http://router",
                offline_ai_dir=tmp_path,
                python_command="py",
            ),
            self.emit,
            asyncio.get_running_loop(),
            run=self.run,
            network=Network(self.get, lambda _host, port: port in self.open_ports),
            clock=lambda: self.now,
        )
        self.checkout = tmp_path

    def emit(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        self.told.set()

    def run(self, argv: list[str], cwd: Path) -> str:
        assert cwd == self.checkout
        if argv == ["py", "-c", ROLES_SCRIPT]:
            self.asked_roles += 1
            if isinstance(self.roles, Exception):
                raise self.roles
            return self.roles
        self.commands.append(argv)
        if self.result is not None:
            raise self.result
        return ""

    def get(self, url: str, _timeout: float) -> Reply:
        answer = self.router if url == "http://router/router/status" else self.health
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer, {}, b"") if isinstance(answer, int) else Reply(200, {}, answer)

    async def switch(self, on: bool) -> None:
        await self.power.handlers()["model_switch"]({"type": "model_switch", "on": on})

    @property
    def last(self) -> dict[str, Any]:
        return self.sent[-1]

    @property
    def state(self) -> str:
        return self.last["state"]


def run(body):
    def wrapper(tmp_path):
        async def go():
            await body(Rig(tmp_path))

        asyncio.run(go())

    return wrapper


class TestSwitchableServer:
    def find(self, chain: Any, roles: dict[str, str] | None = None) -> Server | None:
        return switchable_server(
            {"endpoints": {"chat": chain}}, "chat", ROLES if roles is None else roles
        )

    def test_the_one_a_person_starts_whichever_pc_it_is_on(self):
        assert self.find(CHAIN) == SERVER

    def test_one_that_starts_by_itself_is_passed_over(self):
        assert self.find(CHAIN[1:]) is None
        assert self.find(CHAIN, {}) is None

    @pytest.mark.parametrize(
        "backend",
        [
            "junk",
            {"name": "main", "url": "http://100.64.0.1", "provider": "local"},
            {"name": "main", "url": "http://100.64.0.1:nope", "provider": "local"},
            {"name": "main", "url": "http://100.64.0.1:8082", "provider": "openai"},
        ],
    )
    def test_anything_else_is_passed_over(self, backend):
        assert self.find([backend]) is None

    @pytest.mark.parametrize("status", [None, {}, {"endpoints": []}, {"endpoints": {"chat": 1}}])
    def test_a_status_that_does_not_say(self, status):
        assert switchable_server(status, "chat", ROLES) is None


SILENT = [TimeoutError(), urllib.error.URLError(TimeoutError()), OSError("no route")]


class TestReadState:
    def read(self, answer: int | Exception, *open_ports: int) -> str | None:
        def get(url: str, _timeout: float) -> Reply:
            assert url == "http://100.64.0.1:8082/health"
            if isinstance(answer, Exception):
                raise answer
            return Reply(answer, {}, b"")

        def reach(host: str, port: int) -> bool:
            assert host == "100.64.0.1"
            return port in open_ports

        return read_state(SERVER, get, reach)

    @pytest.mark.parametrize(
        ("answer", "state"),
        [
            (200, "on"),
            (503, "starting"),
            (404, "off"),
            (refused(), "off"),
            (ConnectionRefusedError(), "off"),
        ],
    )
    def test_the_servers_health_is_its_state(self, answer, state):
        assert self.read(answer) == state

    @pytest.mark.parametrize("silence", SILENT)
    def test_a_silent_port_on_a_pc_that_is_there_is_off(self, silence):
        assert self.read(silence, SSH_PORT) == "off"

    @pytest.mark.parametrize("silence", SILENT)
    def test_nothing_there_at_all_is_unreachable(self, silence):
        assert self.read(silence) == "unreachable"

    @pytest.mark.parametrize("silence", SILENT)
    def test_a_server_too_busy_to_say_does_not_say(self, silence):
        assert self.read(silence, 8082, SSH_PORT) is None


def test_an_open_port_is_told_from_a_closed_one():
    with model_power.socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        assert reaches("127.0.0.1", port)
    assert not reaches("127.0.0.1", port)


@pytest.mark.parametrize(
    ("stdout", "stderr", "said"),
    [
        ('main   gpu   {"error": "too little memory"}\nPROBLEMS: start', "", "too little memory"),
        ("", "Traceback\nserve: unknown role or host: main", "serve: unknown role or host: main"),
        ("main gpu {broken\nPROBLEMS: start", "", "PROBLEMS: start"),
        ("", "", "it did not say why"),
    ],
)
def test_the_reason_is_offline_ais_own(stdout, stderr, said):
    assert reason(stdout, stderr) == said


class TestRunScript:
    """The real subprocess, on a stand-in checkout."""

    def test_the_manifest_names_the_roles_a_person_starts_and_their_pcs(self, tmp_path):
        checkout = offline_ai.install(tmp_path)
        told = run_script([sys.executable, "-c", ROLES_SCRIPT], checkout)
        assert json.loads(told) == {"main": offline_ai.PC}

    def test_a_refusal_comes_back_in_its_words(self, tmp_path):
        checkout = offline_ai.install(tmp_path)
        argv = [sys.executable, os.path.join("scripts", "serve.py"), "start", "--role", "main"]
        run_script(argv, checkout)
        offline_ai.refuse(checkout, "only 4.8 GB is free")
        with pytest.raises(ControlError, match=r"^only 4\.8 GB is free$"):
            run_script(argv, checkout)
        assert offline_ai.calls(checkout) == ["start --role main"] * 2

    def test_a_python_that_is_not_there(self, tmp_path):
        with pytest.raises(ControlError):
            run_script([str(tmp_path / "no-python")], tmp_path)

    def test_one_that_never_ends(self, tmp_path, monkeypatch):
        def hang(argv, **_kwargs):
            raise subprocess.TimeoutExpired(argv, 180)

        monkeypatch.setattr(model_power.subprocess, "run", hang)
        with pytest.raises(ControlError, match="timed out"):
            run_script(["py"], tmp_path)


@run
async def test_turned_on_it_is_starting_until_it_answers(rig):
    await rig.power.refresh()
    assert rig.sent == [
        {
            "type": "model_power",
            "available": True,
            "pc": "MODEL-PC",
            "state": "off",
            "busy": "",
            "error": "",
        }
    ]
    await rig.switch(True)
    assert rig.commands == [["py", str(model_power.SERVE), "start", "--role", "main"]]
    assert rig.sent[1]["busy"] == "on"
    assert (rig.state, rig.last["busy"]) == ("starting", "")
    rig.health = 503
    await rig.power.refresh()
    assert rig.state == "starting"
    rig.health = 200
    await rig.power.refresh()
    assert rig.state == "on"

    # Off again, which is no longer read as on its way up.
    rig.health = refused()
    sent = len(rig.sent)
    await rig.switch(False)
    assert rig.commands[1] == ["py", str(model_power.SERVE), "stop", "--role", "main"]
    assert rig.sent[sent]["busy"] == "off"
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
    assert "did not load" in rig.last["error"]
    assert "on MODEL-PC" in rig.last["error"]


@run
async def test_a_start_that_was_refused_says_why_and_stays_off(rig):
    rig.result = ControlError("only 4.8 GB is free")
    await rig.power.refresh()
    await rig.switch(True)
    assert (rig.state, rig.last["busy"]) == ("off", "")
    assert rig.last["error"] == "Could not turn it on: only 4.8 GB is free"


@run
async def test_its_pc_out_of_reach_is_not_off(rig):
    rig.health = TimeoutError()
    await rig.power.refresh()
    assert (rig.state, rig.last["available"]) == ("unreachable", True)
    rig.open_ports = {SSH_PORT}
    await rig.power.refresh()
    assert rig.state == "off"

    # Lost while the model loads: said at once, and still loading once it is back.
    await rig.switch(True)
    assert rig.state == "starting"
    rig.open_ports = set()
    await rig.power.refresh()
    assert rig.state == "unreachable"
    rig.open_ports = {SSH_PORT}
    await rig.power.refresh()
    assert rig.state == "starting"


@run
async def test_a_server_too_busy_to_say_keeps_its_state(rig):
    rig.health = 200
    await rig.power.refresh()
    rig.health = TimeoutError()
    rig.open_ports = {8082, SSH_PORT}
    await rig.power.refresh()
    assert rig.state == "on"
    assert len(rig.sent) == 1


@pytest.mark.parametrize("router", [refused(), b"not json", b"{}"])
def test_with_no_model_listed_there_is_nothing_to_switch(tmp_path, router):
    async def body(rig: Rig) -> None:
        rig.router = router
        await rig.power.refresh()
        assert rig.last["available"] is False
        await rig.switch(True)
        assert rig.commands == []

    run(body)(tmp_path)


@run
async def test_without_offline_ais_checkout_there_is_nothing_to_switch(rig):
    rig.models.unlink()
    await rig.power.refresh()
    assert rig.last["available"] is False
    assert rig.asked_roles == 0


@run
async def test_the_manifest_is_read_again_only_once_it_changes(rig):
    await rig.power.refresh()
    await rig.power.refresh()
    assert rig.asked_roles == 1
    rig.roles = "{}"
    os.utime(rig.models, (1, 1))
    await rig.power.refresh()
    assert rig.asked_roles == 2
    assert rig.last["available"] is False


@pytest.mark.parametrize("failure", [ControlError("no python"), "not json", "[]"])
def test_a_manifest_that_could_not_be_read_is_tried_again_in_a_while(tmp_path, failure):
    async def body(rig: Rig) -> None:
        rig.roles = failure
        await rig.power.refresh()
        await rig.power.refresh()
        assert rig.asked_roles == 1
        assert rig.last["available"] is False
        rig.roles = json.dumps(ROLES)
        rig.now = ROLES_RETRY_SECONDS
        await rig.power.refresh()
        assert rig.last["available"] is True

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
