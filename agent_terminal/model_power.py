"""Turns the user's local model on and off, whichever of their PCs it runs on.

offline-ai runs each model server on one PC. One it does not start by itself
(`autostart = false`) is off until someone wants it, and is what this switches: the first
such in the chain the router lists. Which roles those are, and on which PC, is asked of
offline-ai's own manifest, and the switching is its `scripts/serve.py start|stop`: here
directly, on another PC over SSH. Neither needs an administrator, because such a server's
task runs as the user's own account. Why a start was refused is offline-ai's to say, and
is shown as it said it.

Whether the model runs is read from the server itself, llama-server's `/health`: 200 once
the model is loaded, 503 while it loads. Off, its port refuses on this PC, but on another
PC the firewall drops the attempt, which looks the same as a PC that is not there. So a
silent server's PC is tried at its SSH port, which switching the model needs anyway.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_terminal.desktop import Emit, Handler
from agent_terminal.gitinfo import NO_WINDOW
from agent_terminal.local_models import STATUS_PATH, STATUS_TIMEOUT_SECONDS, Fetch, fetch
from agent_terminal.scaffold import script_env
from agent_terminal.settings import Settings

log = logging.getLogger(__name__)

OFF = "off"
STARTING = "starting"
ON = "on"
UNREACHABLE = "unreachable"

SERVE = Path("scripts") / "serve.py"
MODELS = "models.toml"
# Run in offline-ai's checkout: each role a person starts, and the name of its PC.
ROLES_SCRIPT = """\
import json
from offline_ai import manifest, serve
m = manifest.load()
print(json.dumps({r.name: m.hosts[r.host].hostname or r.host
                  for r in m.roles.values() if serve.launched(r) and not r.autostart}))
"""
# Longer than serve.py's own limit for one start or stop, so its account of it arrives.
SCRIPT_TIMEOUT_SECONDS = 180.0
ROLES_RETRY_SECONDS = 60.0
SSH_PORT = 22
CONNECT_TIMEOUT_SECONDS = 3.0
POLL_SECONDS = 10.0
STARTING_POLL_SECONDS = 3.0
# offline-ai's own limit for a model to load, `serve.py wait`.
START_LIMIT_SECONDS = 15 * 60.0
# Logged as the page is told, wherever the model is. Its wording is from when only this
# PC's own model was shown, and stays: `checks/local_waits.py` reads older logs by it too.
MODEL_LINE = "this PC's model: %s"
NONE_HERE = "none here"


class ControlError(Exception):
    """offline-ai could not do it; the message is its reason."""


@dataclass(frozen=True)
class Server:
    """A model server offline-ai starts on request, and the name of the PC it runs on."""

    role: str
    url: str
    host: str
    port: int
    pc: str


# Runs a command in a folder and returns what it printed. Raises `ControlError`.
Run = Callable[[list[str], Path], str]
# Whether anything accepts a connection at a host and port.
Reaches = Callable[[str, int], bool]


def reason(stdout: str, stderr: str) -> str:
    """Why `serve.py` failed: the `error` of its result line, `<role> <host> {json}`, else
    the last thing it said."""
    for line in stdout.splitlines():
        try:
            result = json.loads(line[line.index("{") :])
        except ValueError:
            continue
        if isinstance(result, dict) and result.get("error"):
            return str(result["error"])
    said = (stderr.strip() or stdout.strip()).splitlines()
    return said[-1] if said else "it did not say why"


def run_script(argv: list[str], cwd: Path) -> str:
    """Blocking, so call it off the event loop."""
    try:
        done = subprocess.run(  # noqa: S603 - offline-ai's script and a role its manifest names
            argv,
            cwd=cwd,
            env=script_env(os.environ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=SCRIPT_TIMEOUT_SECONDS,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ControlError(str(exc)) from exc
    if done.returncode != 0:
        raise ControlError(reason(done.stdout, done.stderr))
    return done.stdout


def reaches(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def switchable_server(status: Any, endpoint: str, roles: dict[str, str]) -> Server | None:
    """The first server in the endpoint's chain that is one of `roles`: role to PC."""
    endpoints = status.get("endpoints") if isinstance(status, dict) else None
    chain = endpoints.get(endpoint) if isinstance(endpoints, dict) else None
    for backend in chain if isinstance(chain, list) else []:
        if not isinstance(backend, dict) or backend.get("provider") != "local":
            continue
        role, url = str(backend.get("name", "")), str(backend.get("url", ""))
        try:
            parts = urlsplit(url)
            host, port = parts.hostname, parts.port
        except ValueError:
            continue
        if role in roles and host and port:
            return Server(role, url.rstrip("/"), host, port, roles[role])
    return None


def read_state(server: Server, get: Fetch = fetch, reach: Reaches = reaches) -> str | None:
    """Whether the server's model is loaded, or its PC out of reach. None when the server is
    there but did not say in time, as one busy loading or answering may not."""
    try:
        reply = get(f"{server.url}/health", STATUS_TIMEOUT_SECONDS)
    except OSError as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(cause, ConnectionRefusedError):
            return OFF
        if reach(server.host, server.port):
            return None
        return OFF if reach(server.host, SSH_PORT) else UNREACHABLE
    # Any other answer is another program's, on the port.
    return {200: ON, 503: STARTING}.get(reply.status, OFF)


@dataclass(frozen=True)
class Network:
    """How the router, the server and its PC are asked."""

    get: Fetch = fetch
    reach: Reaches = reaches


REAL_NETWORK = Network()


class ModelPower:
    """Says whether the model is on, and where, and switches it when the page asks."""

    def __init__(
        self,
        settings: Settings,
        emit: Emit,
        loop: asyncio.AbstractEventLoop,
        run: Run = run_script,
        network: Network = REAL_NETWORK,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._emit = emit
        self._loop = loop
        self._run = run
        self._network = network
        self._clock = clock
        # What offline-ai's manifest said, and the age of the manifest that said it.
        self._roles: dict[str, str] = {}
        self._roles_from: float | None = None
        self._ask_roles_at = 0.0
        self._server: Server | None = None
        self._state = OFF
        # What it is being turned, "on" or "off", while that is under way.
        self._busy = ""
        self._error = ""
        # Set by turning it on: until then, silence means it is still on its way up.
        self._start_by: float | None = None
        self._sent: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    def handlers(self) -> dict[str, Handler]:
        """The message types answered here."""
        return {"model_power": self._on_asked, "model_switch": self._on_switch}

    async def _on_asked(self, _message: dict[str, Any]) -> None:
        """Start watching, or, for a page that has reloaded, say it again."""
        if self._task is None:
            self._task = self._loop.create_task(self._watch())
        elif self._sent is not None:
            self._emit(self._sent)

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _watch(self) -> None:
        while True:
            await self.refresh()
            starting = self._state == STARTING
            await asyncio.sleep(STARTING_POLL_SECONDS if starting else POLL_SECONDS)

    def _switchable(self) -> dict[str, str]:
        """Blocking: the roles a person starts, asked again only when offline-ai's manifest
        changes. A failure keeps the last answer and is tried again in a minute."""
        checkout = self._settings.offline_ai_root
        try:
            changed = (checkout / MODELS).stat().st_mtime
        except OSError:
            return {}
        if changed == self._roles_from or self._clock() < self._ask_roles_at:
            return self._roles
        try:
            told = json.loads(
                self._run([self._settings.python_command, "-c", ROLES_SCRIPT], checkout)
            )
            self._roles = {str(role): str(pc) for role, pc in told.items()}
            self._roles_from = changed
        except (ControlError, ValueError, AttributeError) as exc:
            self._ask_roles_at = self._clock() + ROLES_RETRY_SECONDS
            log.warning("offline-ai at %s did not say which models it runs: %s", checkout, exc)
        return self._roles

    def _look(self) -> tuple[Server | None, str | None]:
        """Blocking: the server to switch, and its state."""
        base = self._settings.local_router_url.rstrip("/")
        get, reach = self._network.get, self._network.reach
        try:
            status = json.loads(get(base + STATUS_PATH, STATUS_TIMEOUT_SECONDS).body)
        except (OSError, ValueError):
            return None, OFF
        server = switchable_server(status, self._settings.local_endpoint, self._switchable())
        return server, read_state(server, get, reach) if server else OFF

    async def refresh(self) -> None:
        self._server, state = await self._loop.run_in_executor(None, self._look)
        if state is not None:
            self._state = self._settled(state)
        self._send()

    def _settled(self, state: str) -> str:
        """The state to show. Its launcher takes a while to open the port, so a model
        just turned on is starting until it answers or runs out of time."""
        if self._start_by is None or state == UNREACHABLE:
            return state
        if state == ON:
            self._start_by = None
        elif self._clock() < self._start_by:
            return STARTING
        else:
            self._start_by = None
            logs = self._settings.local_clients_dir.parent / "logs"
            where = f" on {self._server.pc}" if self._server else ""
            self._error = f"It did not load within 15 minutes. Its logs are in {logs}{where}."
        return state

    async def _on_switch(self, message: dict[str, Any]) -> None:
        """Turn the model on or off, through offline-ai."""
        on, server = message["on"] is True, self._server
        if self._busy or server is None:
            return
        turned = "on" if on else "off"
        self._busy, self._error = turned, ""
        self._send()
        verb = "start" if on else "stop"
        argv = [self._settings.python_command, str(SERVE), verb, "--role", server.role]
        checkout = self._settings.offline_ai_root
        try:
            await self._loop.run_in_executor(None, self._run, argv, checkout)
        except ControlError as exc:
            self._error = f"Could not turn it {turned}: {exc}"
        finally:
            self._busy = ""
        log.info("turning %s %s on %s: %s", server.role, turned, server.pc, self._error or "done")
        if not self._error:
            self._start_by = self._clock() + START_LIMIT_SECONDS if on else None
        await self.refresh()

    def _send(self) -> None:
        message = {
            "type": "model_power",
            "available": self._server is not None,
            "pc": self._server.pc if self._server else "",
            "state": self._state,
            "busy": self._busy,
            "error": self._error,
        }
        if message != self._sent:
            self._sent = message
            log.info(MODEL_LINE, self._state if self._server else NONE_HERE)
            self._emit(message)
