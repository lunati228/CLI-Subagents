"""A local companion for hosts without an MCP Apps renderer."""

from __future__ import annotations

import json
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .data import Feed
from .mcp import html


class Server(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, session: str | None):
        self.feed = Feed(session)
        self.token = secrets.token_urlsafe(32)
        self.last_read = time.monotonic()
        super().__init__(("127.0.0.1", 0), Handler)
        self.timeout = 1
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(4)
        return sock, address

    def handle_error(self, request, client_address):
        # A closed tab is normal. Do not log request data or local paths.
        pass


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, format, *args):
        pass

    def _reply(self, status: int, body: bytes = b"", nonce: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if nonce else "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        policy = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if nonce:
            policy += f"; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'"
        self.send_header("Content-Security-Policy", policy)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path != "/" or self.headers.get_all("Host") != [self.server.host]:
            return self._reply(404)
        nonce = secrets.token_urlsafe(24)
        self._reply(200, html(nonce).encode("utf-8"), nonce)

    def do_POST(self):
        auth = self.headers.get_all("Authorization") or []
        if (self.path != "/read" or self.headers.get_all("Host") != [self.server.host]
                or self.headers.get_all("Origin") != [self.server.origin]
                or len(auth) != 1 or not auth[0].isascii()
                or not secrets.compare_digest(auth[0], "Bearer " + self.server.token)):
            return self._reply(403)
        lengths = self.headers.get_all("Content-Length") or []
        if ("Transfer-Encoding" in self.headers or self.headers.get_all("Content-Type") != ["application/json"]
                or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                or len(lengths[0]) > 4 or int(lengths[0]) > 1024):
            return self._reply(400)
        try:
            request = json.loads(self.rfile.read(int(lengths[0])).decode("utf-8"))
            if not isinstance(request, dict):
                return self._reply(400)
            result = json.dumps(self.server.feed.read(request), allow_nan=False).encode("ascii")
        except (ValueError, RecursionError):
            return self._reply(400)
        except Exception:  # noqa: BLE001 - report a generic error without leaking backend details
            return self._reply(503)
        self.server.last_read = time.monotonic()
        self._reply(200, result)


def run(session: str | None = None, no_open: bool = False) -> int:
    try:
        with Server(session) as server:
            # Fragments stay out of HTTP requests. The page immediately clears
            # this one and keeps the token in memory only for this open tab.
            url = f"{server.origin}/#{server.token}"
            if no_open or not webbrowser.open(url):
                print(f"Open this private link on this computer only.\n{url}", flush=True)
            print("CLI Subagents panel running. Press Ctrl+C to stop.", flush=True)
            while time.monotonic() - server.last_read < 1800:
                server.handle_request()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        raise RuntimeError("Could not open the local panel. Check loopback access.") from exc
    return 0
