"""Turns this PC's own model on and off, for a PC without the memory to keep it loaded.

offline-ai installs each model server it runs on a PC as a SYSTEM scheduled task,
`offline-ai-<role>`, whose launcher is `<store>\\run\\<role>.ps1`. The router's status names
the role and its address, so which model this is stays offline-ai's to say. Only an
administrator may start or stop such a task: Windows asks the user each time. offline-ai's
own `serve.py start` gets there by SSH through another PC of the user's, which may be off.

Whether the model runs is read from the server itself, llama-server's `/health`: 200 once
the model is loaded, 503 while it loads, and nothing listening when it is off.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_terminal.desktop import Emit, Handler
from agent_terminal.elevate import DeclinedError, run_elevated
from agent_terminal.local_models import STATUS_PATH, STATUS_TIMEOUT_SECONDS, Fetch, fetch
from agent_terminal.settings import Settings

log = logging.getLogger(__name__)

OFF = "off"
STARTING = "starting"
ON = "on"

# The role goes into a script run as administrator, so nothing but a plain name does.
ROLE = re.compile(r"[A-Za-z0-9_-]+")
POLL_SECONDS = 10.0
STARTING_POLL_SECONDS = 3.0
# offline-ai's own limit for a model to load, `serve.py wait`.
START_LIMIT_SECONDS = 15 * 60.0
# Logged as the page is told; read by `checks/local_waits.py`.
MODEL_LINE = "this PC's model: %s"


@dataclass(frozen=True)
class Server:
    """A model server offline-ai runs on this PC."""

    role: str
    url: str
    port: int


def is_this_pc(host: str) -> bool:
    """Whether `host` is an address of this PC: only then can a socket be bound to it."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
    except OSError:
        return False
    return True


def own_server(
    status: Any, endpoint: str, run_dir: Path, here: Callable[[str], bool] = is_this_pc
) -> Server | None:
    """The first server in the endpoint's chain that offline-ai launches on this PC."""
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
        if not (ROLE.fullmatch(role) and host and port):
            continue
        if (run_dir / f"{role}.ps1").is_file() and here(host):
            return Server(role, url.rstrip("/"), port)
    return None


def read_state(server: Server, get: Fetch = fetch) -> str | None:
    """Whether the server's model is loaded. None when it did not say in time, as one
    busy loading or answering may not."""
    try:
        reply = get(f"{server.url}/health", STATUS_TIMEOUT_SECONDS)
    except ConnectionRefusedError:
        return OFF
    except urllib.error.URLError as exc:
        return OFF if isinstance(exc.reason, ConnectionRefusedError) else None
    except OSError:
        return None
    # Any other answer is another program's, on the port.
    return {200: ON, 503: STARTING}.get(reply.status, OFF)


def switch_script(server: Server, on: bool) -> str:
    """What the administrator runs. Stopping the task leaves the server it started, so
    that is ended too, by its port as offline-ai's `serve.py stop` does."""
    task = f"offline-ai-{server.role}"
    if on:
        body = f"Start-ScheduledTask -TaskName '{task}'"
    else:
        body = (
            f"Stop-ScheduledTask -TaskName '{task}';"
            "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\""
            f" | Where-Object {{ $_.CommandLine -match '--port {server.port}(\\s|$)' }}"
            " | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Ignore }"
        )
    return f"$ErrorActionPreference='Stop'; try {{ {body}; exit 0 }} catch {{ exit 1 }}"


class ModelPower:
    """Says whether this PC's model is on, and switches it when the page asks."""

    def __init__(
        self,
        settings: Settings,
        emit: Emit,
        loop: asyncio.AbstractEventLoop,
        elevated: Callable[[str], int] = run_elevated,
        get: Fetch = fetch,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._emit = emit
        self._loop = loop
        self._elevated = elevated
        self._get = get
        self._clock = clock
        self._server: Server | None = None
        self._state = OFF
        self._busy = False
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

    def _look(self) -> tuple[Server | None, str | None]:
        """Blocking: the server on this PC, and its state."""
        base = self._settings.local_router_url.rstrip("/")
        try:
            status = json.loads(self._get(base + STATUS_PATH, STATUS_TIMEOUT_SECONDS).body)
        except (OSError, ValueError):
            return None, OFF
        run_dir = self._settings.local_clients_dir.parent / "run"
        server = own_server(status, self._settings.local_endpoint, run_dir)
        return server, read_state(server, self._get) if server else OFF

    async def refresh(self) -> None:
        self._server, state = await self._loop.run_in_executor(None, self._look)
        if state is not None:
            self._state = self._settled(state)
        self._send()

    def _settled(self, state: str) -> str:
        """The state to show. Its launcher takes a while to open the port, so a model
        just turned on is starting until it answers or runs out of time."""
        if self._start_by is None:
            return state
        if state == ON:
            self._start_by = None
        elif self._clock() < self._start_by:
            return STARTING
        else:
            self._start_by = None
            logs = self._settings.local_clients_dir.parent / "logs"
            self._error = f"It did not load within 15 minutes. Its logs are in {logs}."
        return state

    async def _on_switch(self, message: dict[str, Any]) -> None:
        """Turn the model on or off, once the user agrees to Windows' prompt."""
        on, server = message["on"] is True, self._server
        if self._busy or server is None:
            return
        self._busy, self._error = True, ""
        self._send()
        try:
            code = await self._loop.run_in_executor(None, self._elevated, switch_script(server, on))
            if code != 0:
                self._error = (
                    f"Windows could not {'start' if on else 'stop'} offline-ai-{server.role}."
                )
        except DeclinedError:
            self._error = "Windows was not given permission, so nothing changed."
        except OSError as exc:
            self._error = f"Could not ask Windows for permission: {exc}"
        finally:
            self._busy = False
        log.info("turning %s %s: %s", server.role, "on" if on else "off", self._error or "done")
        if not self._error:
            self._start_by = self._clock() + START_LIMIT_SECONDS if on else None
        await self.refresh()

    def _send(self) -> None:
        message = {
            "type": "model_power",
            "available": self._server is not None,
            "state": self._state,
            "busy": self._busy,
            "error": self._error,
        }
        if message != self._sent:
            self._sent = message
            log.info(MODEL_LINE, self._state if self._server else "none here")
            self._emit(message)
