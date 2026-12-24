"""Whether the user's own models can answer a local tab, asked of offline-ai's router.

Every client PC runs that router: one URL per endpoint (`/chat/...`), the first backend
in the endpoint's chain that answers behind it. Which models, PCs or cloud providers make
up a chain is offline-ai's business, so this asks only the router, by endpoint name, and
repeats back only the names the router gives its backends.

Two questions, as the router answers them (offline-ai's `router.py`):

    GET /router/status            every backend, and per endpoint once the router knows
                                  them: `{"endpoints": {"chat": [{"name", "up", ...}]}}`,
                                  or only a flat `{"backends": [...]}` from an older one
    GET /<endpoint>/v1/models     tried through the chain like any request: a backend's
                                  own answer with `X-Offline-AI-Backend: <name>`, or the
                                  router's 502 `{"error": "no backend answered", "tried"}`

A backend's `up` is not taken as an answer: one never tried, or last tried more than the
router's hold-off ago, reads `up` while its server is off. So the models are judged by a
request through the endpoint, which the router sends to each backend in turn.

A chain may end in a backend whose `provider` is `placeholder`: the router itself, giving
every request a canned reply when no model does. Its answer means the models are down.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from typing import Any

from agent_terminal.settings import Settings

BACKEND_HEADER = "X-Offline-AI-Backend"
STATUS_PATH = "/router/status"
PLACEHOLDER = "placeholder"
# How long the router may take to say it is there at all, before the slower probe.
STATUS_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes


# Fetches a URL with a timeout. Raises `OSError` when nothing answers.
Fetch = Callable[[str, float], Reply]


@dataclass(frozen=True)
class ModelsHealth:
    """What the router said. `backend` is the name of the one that answered; `problem`
    says, in a line, why none could; `tried` is the router's own account of each."""

    ok: bool
    backend: str = ""
    problem: str = ""
    tried: tuple[str, ...] = ()


def fetch(url: str, timeout: float) -> Reply:
    """GET `url`, never through a proxy: the router is on this PC. An HTTP error status
    is a reply like any other."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return Reply(response.status, _headers(response.headers), response.read())
    except urllib.error.HTTPError as exc:
        return Reply(exc.code, _headers(exc.headers), exc.read())


def _headers(message: Message | None) -> dict[str, str]:
    return {key.lower(): value for key, value in (message or {}).items()}


def _json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def endpoint_backends(status: Any, endpoint: str) -> list[str] | None:
    """The names of the backends behind `endpoint`, or None when the status does not
    say: a router from before endpoints were reported lists its backends flat."""
    if not isinstance(status, dict):
        return None
    endpoints = status.get("endpoints")
    if not isinstance(endpoints, dict):
        return None
    backends = endpoints.get(endpoint)
    if not isinstance(backends, list):
        return []
    return [str(b.get("name", "?")) for b in backends if isinstance(b, dict)]


def is_placeholder(status: Any, endpoint: str, backend: str) -> bool:
    """Whether the `backend` that answered `endpoint` is the router's own stand-in, by the
    provider its status gives it. An older router's flat list is read the same way."""
    if not isinstance(status, dict):
        return False
    endpoints = status.get("endpoints")
    rows = endpoints.get(endpoint) if isinstance(endpoints, dict) else status.get("backends")
    return isinstance(rows, list) and any(
        isinstance(row, dict)
        and row.get("name") == backend
        and row.get("provider") == PLACEHOLDER
        for row in rows
    )


def tried_of(body: bytes) -> tuple[str, ...]:
    """Each backend's failure, from the router's 502."""
    payload = _json(body)
    tried = payload.get("tried") if isinstance(payload, dict) else None
    return tuple(str(item) for item in tried) if isinstance(tried, list) else ()


def check(router_url: str, endpoint: str, timeout: float, get: Fetch = fetch) -> ModelsHealth:
    """Whether a request to `endpoint` through the router reaches a model now."""
    base = router_url.rstrip("/")
    try:
        status = get(base + STATUS_PATH, STATUS_TIMEOUT_SECONDS)
    except (OSError, ValueError) as exc:
        return ModelsHealth(False, problem=f"The model router is not answering at {base} ({exc}).")
    if status.status != 200:
        return ModelsHealth(False, problem=f"The model router at {base} said HTTP {status.status}.")
    known = _json(status.body)
    if endpoint_backends(known, endpoint) == []:
        return ModelsHealth(False, problem=f"The model router has no '{endpoint}' endpoint.")
    try:
        probe = get(f"{base}/{endpoint}/v1/models", timeout)
    except (OSError, ValueError) as exc:
        return ModelsHealth(False, problem=f"The model router did not answer in time ({exc}).")
    backend = probe.headers.get(BACKEND_HEADER.lower(), "")
    if backend and is_placeholder(known, endpoint, backend):
        problem = f"No model behind '{endpoint}' is running."
        return ModelsHealth(False, backend=backend, problem=problem)
    if backend:
        # A backend answered, whatever it made of the question.
        return ModelsHealth(True, backend=backend)
    if probe.status == 502:
        return ModelsHealth(
            False, problem=f"Every '{endpoint}' backend is down.", tried=tried_of(probe.body)
        )
    if 200 <= probe.status < 300:
        return ModelsHealth(True)
    return ModelsHealth(False, problem=f"The model router said HTTP {probe.status}.")


def check_settings(settings: Settings) -> ModelsHealth:
    return check(settings.local_router_url, settings.local_endpoint, settings.local_probe_seconds)


def down_text(health: ModelsHealth, retry_seconds: float) -> str:
    """What a local tab shows while its models are down, as terminal text."""
    lines = [
        "",
        "\x1b[1;33mLocal models unavailable.\x1b[0m " + health.problem,
        *(f"  {line}" for line in health.tried),
        f"Asking again every {retry_seconds:g} s; the tool starts once they answer.",
        "Close this tab to give up.",
    ]
    return "\r\n".join(lines) + "\r\n"


def serving_text(health: ModelsHealth, endpoint: str) -> str:
    """The line a local tab starts with, naming the backend that answered."""
    if not health.backend:
        return ""
    return f"Local models: '{endpoint}' is answered by {health.backend}.\r\n"
