"""Stands in for offline-ai's router in the window tests: one model, on or off, and the
placeholder that answers in its place, as the real chain ends in one. It is the model's
own server too, answering `/health`."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeRouter:
    """Serves on a loopback port from construction until `close`."""

    def __init__(self, on: bool) -> None:
        self.on = on
        router = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def do_GET(self) -> None:
                off = self.path == "/health" and not router.on
                self.send_response(404 if off else 200)
                if self.path == "/router/status":
                    body = json.dumps({"endpoints": {"chat": router.chain()}}).encode()
                else:
                    self.send_header("X-Offline-AI-Backend", "main" if router.on else "placeholder")
                    body = b'{"data": []}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def chain(self) -> list[dict[str, str]]:
        return [
            {"name": "main", "provider": "local", "url": self.url},
            {"name": "placeholder", "provider": "placeholder", "url": ""},
        ]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
