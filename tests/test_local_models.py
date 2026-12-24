"""The router probe, against a stub of offline-ai's router served over real HTTP.

The stub answers as the router does (offline-ai's `offline_ai/router.py`): `/router/status`
as JSON, and a request through an endpoint either a backend's own reply with
`X-Offline-AI-Backend`, or the router's 502 naming what it tried. No real model is needed.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_terminal.local_models import (
    ModelsHealth,
    Reply,
    check,
    check_settings,
    down_text,
    endpoint_backends,
    fetch,
    is_placeholder,
    serving_text,
    tried_of,
)
from agent_terminal.settings import Settings

Route = tuple[int, dict[str, str], bytes]


def as_json(status: int, payload: object, **headers: str) -> Route:
    return status, {"Content-Type": "application/json", **headers}, json.dumps(payload).encode()


STATUS_WITH_ENDPOINTS = as_json(
    200,
    {
        "default": "chat",
        "endpoints": {"chat": [{"name": "main", "up": True}, {"name": "fallback", "up": True}]},
        "backends": [],
    },
)
# A router from before endpoints were reported: its backends, flat.
FLAT_STATUS = as_json(200, {"backends": [{"name": "main", "up": True, "last_error": ""}]})
ANSWERED = as_json(200, {"data": [{"id": "chat"}]}, **{"X-Offline-AI-Backend": "fallback"})
NONE_ANSWERED = as_json(
    502,
    {
        "error": "no backend answered",
        "endpoint": "chat",
        "tried": ["main: ConnectionRefusedError: refused", "fallback: TimeoutError: timed out"],
    },
)


class StubRouter:
    """Serves `routes` by path; anything else is a 404 with no backend header."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.asked: list[str] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def do_GET(self) -> None:
                stub.asked.append(self.path)
                status, headers, body = stub.routes.get(self.path, (404, {}, b"{}"))
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def router() -> Iterator[StubRouter]:
    stub = StubRouter()
    stub.thread.start()
    try:
        yield stub
    finally:
        stub.close()


@pytest.fixture
def closed_url() -> str:
    """A loopback port nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class TestCheck:
    def test_a_backend_answering_names_itself(self, router):
        router.routes = {"/router/status": STATUS_WITH_ENDPOINTS, "/chat/v1/models": ANSWERED}
        assert check(router.url, "chat", 5) == ModelsHealth(True, backend="fallback")
        assert router.asked == ["/router/status", "/chat/v1/models"]

    def test_every_backend_down_is_said_with_what_was_tried(self, router):
        router.routes = {"/router/status": STATUS_WITH_ENDPOINTS, "/chat/v1/models": NONE_ANSWERED}
        health = check(router.url, "chat", 5)
        assert not health.ok
        assert health.problem == "Every 'chat' backend is down."
        assert health.tried == (
            "main: ConnectionRefusedError: refused",
            "fallback: TimeoutError: timed out",
        )

    def test_backends_reported_up_are_not_believed_without_an_answer(self, router):
        # The router reads a backend `up` once its hold-off has passed, server off or not.
        router.routes = {"/router/status": FLAT_STATUS, "/chat/v1/models": NONE_ANSWERED}
        assert not check(router.url, "chat", 5).ok

    @pytest.mark.parametrize("flat", [False, True])
    def test_the_routers_own_placeholder_answering_means_no_model_is_running(self, router, flat):
        # As the real router did on 2026-12-24, with every model off.
        chain = [
            {"name": "main", "provider": "local", "up": True},
            {"name": "stand-in", "provider": "placeholder", "up": True},
        ]
        status = {"backends": chain} if flat else {"endpoints": {"chat": chain}}
        answered = as_json(200, {"data": []}, **{"X-Offline-AI-Backend": "stand-in"})
        router.routes = {"/router/status": as_json(200, status), "/chat/v1/models": answered}
        assert check(router.url, "chat", 5) == ModelsHealth(
            False, backend="stand-in", problem="No model behind 'chat' is running."
        )

    def test_no_router_is_said_and_names_where_it_was_looked_for(self, closed_url):
        health = check(closed_url, "chat", 5)
        assert not health.ok
        assert health.problem.startswith(f"The model router is not answering at {closed_url}")

    def test_a_router_without_the_endpoint(self, router):
        router.routes = {"/router/status": as_json(200, {"endpoints": {"embed": []}})}
        health = check(router.url, "chat", 5)
        assert health == ModelsHealth(False, problem="The model router has no 'chat' endpoint.")
        assert router.asked == ["/router/status"]

    def test_an_older_router_listing_backends_flat_is_still_probed(self, router):
        router.routes = {"/router/status": FLAT_STATUS, "/chat/v1/models": ANSWERED}
        assert check(router.url + "/", "chat", 5).ok

    def test_a_status_page_that_fails_is_not_a_router(self, router):
        router.routes = {"/router/status": (500, {}, b"oops")}
        assert check(router.url, "chat", 5).problem.endswith("said HTTP 500.")

    def test_a_backend_refusing_the_question_still_answered(self, router):
        refused = as_json(401, {"error": "no key"}, **{"X-Offline-AI-Backend": "cloud"})
        router.routes = {"/router/status": STATUS_WITH_ENDPOINTS, "/chat/v1/models": refused}
        assert check(router.url, "chat", 5) == ModelsHealth(True, backend="cloud")

    def test_an_answer_without_a_backend_name_is_still_an_answer(self, router):
        router.routes = {"/router/status": FLAT_STATUS, "/chat/v1/models": as_json(200, {})}
        assert check(router.url, "chat", 5) == ModelsHealth(True)

    def test_any_other_failure_names_the_status(self, router):
        router.routes = {"/router/status": FLAT_STATUS}
        assert check(router.url, "chat", 5).problem == "The model router said HTTP 404."

    def test_a_probe_that_times_out_is_said(self):
        def get(url: str, _timeout: float) -> Reply:
            if url.endswith("/router/status"):
                return Reply(200, {}, b"{}")
            raise TimeoutError("timed out")

        health = check("http://router", "chat", 1, get)
        assert health.problem == "The model router did not answer in time (timed out)."

    def test_settings_name_the_router_and_endpoint(self, router):
        router.routes = {"/router/status": FLAT_STATUS, "/code/v1/models": ANSWERED}
        settings = Settings(local_router_url=router.url, local_endpoint="code")
        assert check_settings(settings).ok


def test_fetch_returns_an_error_status_as_a_reply(router):
    router.routes = {"/x": as_json(502, {"tried": []}, **{"X-Offline-AI-Backend": "b"})}
    reply = fetch(router.url + "/x", 5)
    assert reply.status == 502
    assert reply.headers["x-offline-ai-backend"] == "b"


class TestEndpointBackends:
    def test_names_in_chain_order(self):
        status = {"endpoints": {"chat": [{"name": "a"}, {"name": "b"}, "junk"]}}
        assert endpoint_backends(status, "chat") == ["a", "b"]

    def test_an_endpoint_not_listed_has_none(self):
        assert endpoint_backends({"endpoints": {"embed": []}}, "chat") == []
        assert endpoint_backends({"endpoints": {"chat": "x"}}, "chat") == []

    @pytest.mark.parametrize("status", [None, [], {"backends": []}, {"endpoints": []}])
    def test_a_status_without_endpoints_does_not_say(self, status):
        assert endpoint_backends(status, "chat") is None


class TestIsPlaceholder:
    def test_by_provider_and_only_the_one_that_answered(self):
        chain = [{"name": "main", "provider": "local"}, {"name": "p", "provider": "placeholder"}]
        status = {"endpoints": {"chat": chain}}
        assert is_placeholder(status, "chat", "p")
        assert not is_placeholder(status, "chat", "main")
        assert not is_placeholder(status, "embed", "p")

    @pytest.mark.parametrize("status", [None, [], {}, {"backends": "x"}, {"backends": ["junk"]}])
    def test_a_status_that_does_not_say_names_none(self, status):
        assert not is_placeholder(status, "chat", "p")


def test_tried_of_reads_the_routers_502_and_nothing_else():
    assert tried_of(b'{"tried": ["a: x", 3]}') == ("a: x", "3")
    assert tried_of(b"not json") == ()
    assert tried_of(b'{"tried": "a"}') == ()
    assert tried_of(b"\xff") == ()


def test_down_text_says_what_is_wrong_and_what_happens_next():
    health = ModelsHealth(False, problem="Every 'chat' backend is down.", tried=("main: off",))
    text = down_text(health, 15)
    assert "Local models unavailable." in text
    assert "Every 'chat' backend is down." in text
    assert "  main: off\r\n" in text
    assert "every 15 s" in text
    assert "Close this tab" in text
    assert "\n" not in text.replace("\r\n", "")


def test_serving_text_names_the_backend_only_when_known():
    assert serving_text(ModelsHealth(True, backend="main"), "chat") == (
        "Local models: 'chat' is answered by main.\r\n"
    )
    assert serving_text(ModelsHealth(True), "chat") == ""
