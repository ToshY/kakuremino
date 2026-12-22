import json
import os
import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
from hypothesis import settings

from kakuremino.ca import CertificateAuthority
from kakuremino.config import Config, Route
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig

FIXTURES = Path(__file__).parent / "fixtures"

# A `list` source's download, in the formats proxy services use.
PROXY_LIST = b"""# exported proxies
198.51.100.1:8080
198.51.100.2:8080:alice:s3cret
socks5h://bob:pw@203.0.113.7:1080

not a proxy
"""


# Property tests (test_properties.py): few examples and a fixed seed in normal runs, so CI stays
# fast and deterministic; `task fuzz` picks the "fuzz" profile.
settings.register_profile(
    "ci", max_examples=200, derandomize=True, database=None, deadline=None
)
settings.register_profile("fuzz", max_examples=5000, deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


class FakeSite(BaseHTTPRequestHandler):
    """Imitates normal pages, bot-protected pages and redirects."""

    solver_payloads: ClassVar[list[dict[str, Any]]] = []
    flaky_hits: ClassVar[dict[str, int]] = {}

    def do_HEAD(self) -> None:
        self.head_only = True
        self.do_GET()

    def do_GET(self) -> None:
        if self.path.startswith("http://"):
            # As a forward proxy: the request line holds the absolute URL.
            self._reply(200, f"via proxy: {self.path}".encode(), "text/plain")
            return
        if self.path.endswith("/health"):
            # The fake solver's health check; /starting/ is TRAWL before its browsers run.
            status = 503 if self.path.startswith("/starting/") else 200
            self._reply(status, b'{"status": "ok"}', "application/json")
            return
        if not (
            self._page() or self._clearance() or self._redirect() or self._generated()
        ):
            self._reply(404, b"not found")

    def _page(self) -> bool:
        """Fixed pages; False when the path isn't one."""
        user_agent = self.headers.get("User-Agent", "")
        match self.path:
            case "/ok":
                self._reply(200, b"<html>real page</html>")
            case "/echo-ua":
                self._reply(200, user_agent.encode(), "text/plain")
            case "/protected":
                if "Chrome" in user_agent:
                    self._reply(200, b"<html>real page</html>")
                else:
                    self._reply(
                        403,
                        b"<html>blocked</html>",
                        headers={"cf-mitigated": "challenge"},
                    )
            case "/challenge":
                self._reply(200, b"<html><title>Just a moment...</title></html>")
            case "/titled":
                title = b"<title>\n  Macaroni &amp; cheese\n  | Recipes</title>"
                self._reply(200, b"<html><head>" + title + b"</head></html>")
            case "/echo-credentials":
                seen = {
                    name: self.headers.get(name, "-")
                    for name in ("Authorization", "Cookie", "X-Custom")
                }
                self._reply(200, json.dumps(seen).encode(), "application/json")
            case "/method":
                self._reply(200, b"GET", "text/plain")
            case "/cookies":
                cookies = [
                    "a=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT; Path=/",
                    "b=2; Expires=Thu, 22 Oct 2037 07:28:00 GMT; Path=/",
                ]
                self._reply(200, b"cookies", cookies=cookies)
            case "/binary":
                self._reply(200, b"\x89PNG\r\n\x1a\n\x00\xff", "image/png")
            case "/proxy-list":
                self._reply(200, PROXY_LIST, "text/plain")
            case "/rate-limited":
                self._reply(429, b"slow down", headers={"Retry-After": "7"})
            case path if path.startswith("/echo-path"):
                # The path and query exactly as they arrived.
                self._reply(200, path.encode(), "text/plain")
            case "/echo-headers":
                headers = {k.lower(): v for k, v in self.headers.items()}
                self._reply(200, json.dumps(headers).encode(), "application/json")
            case _:
                return False
        return True

    def _clearance(self) -> bool:
        """Pages behind a solved challenge, like Cloudflare after a browser solved it."""
        challenge = {"cf-mitigated": "challenge"}
        match self.path:
            case "/needs-clearance":
                cleared = "cf_clearance=token" in self.headers.get("Cookie", "")
                agent = self.headers.get("User-Agent", "")
                if cleared and agent == "Mozilla/5.0 Chrome/152.0.0.0":
                    self._reply(200, b"<html>real page</html>")
                else:
                    self._reply(403, b"<html>challenge</html>", headers=challenge)
            case "/never-clears":
                self._reply(403, b"<html>challenge</html>", headers=challenge)
            case _:
                return False
        return True

    def _redirect(self) -> bool:
        """Redirect pages; False when the path isn't one."""
        port = self.headers["Host"].rsplit(":", 1)[1]
        locations = {
            "/redirect": "/ok",
            "/redirect-loop": "/redirect-loop",
            # Same server, other origin (host name instead of IP).
            "/redirect-to-localhost": f"http://localhost:{port}/echo-credentials",
            "/redirect-private": f"http://[::1]:{port}/ok",
            # Hosts that parsers read differently ("%6c" is "l"), or that aren't valid at all.
            "/redirect-encoded": f"http://%6cocalhost:{port}/ok",
            "/redirect-bad-port": "http://127.0.0.1:99999/ok",
            "/redirect-bracketed-ipv4": "http://[127.0.0.1]/ok",
            "/redirect-bad-host": f"http://+a.example:{port}/ok",
        }
        if self.path == "/redirect-with-cookie":
            self._reply(
                302, b"", headers={"Location": "/cookies"}, cookies=["r=0; Path=/"]
            )
        elif self.path in locations:
            self._reply(302, b"", headers={"Location": locations[self.path]})
        else:
            return False
        return True

    def _generated(self) -> bool:
        """Pages with a parameter in the path; False when the path isn't one."""
        match self.path.split("/"):
            case ["", "flaky", _, _]:
                self._flaky(self.path)
            case ["", "big", size]:
                self._reply(200, b"x" * int(size), "text/plain")
            case ["", "big-unsized", size]:
                # No Content-Length: the size only shows while downloading.
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"x" * int(size))
                self.close_connection = True
            case _:
                return False
        return True

    def _flaky(self, path: str) -> None:
        """/flaky/<key>/<n>: 503 with Retry-After for the first n requests of <key>, then 200."""
        _, _, key, failures = path.split("/")
        hits = FakeSite.flaky_hits.get(key, 0) + 1
        FakeSite.flaky_hits[key] = hits
        if hits <= int(failures):
            self._reply(503, b"busy", headers={"Retry-After": "0"})
        else:
            self._reply(200, b"<html>finally</html>")

    def do_POST(self) -> None:
        """/form echoes the posted form; /v1 imitates a FlareSolverr-compatible solver."""
        if self.path.startswith("/flaky/"):
            self._flaky(self.path)
            return
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/redirect-post/"):
            status = int(self.path.rsplit("/", 1)[1])
            self._reply(status, b"", headers={"Location": "/method"})
            return
        if self.path == "/method":
            self._reply(200, f"POST {data.decode()}".encode(), "text/plain")
            return
        if self.path == "/form":
            content_type = self.headers.get("Content-Type", "")
            self._reply(200, f"posted: {data.decode()} ({content_type})".encode())
            return
        payload = json.loads(data)
        FakeSite.solver_payloads.append(payload)
        if payload["url"].endswith("/fs-malformed"):
            self._reply(
                200,
                b'{"status": "ok", "solution": "not an object"}',
                "application/json",
            )
            return
        if payload["url"].endswith("/fs-error"):
            body: dict[str, Any] = {"status": "error", "message": "Error: timeout"}
        elif payload["url"].endswith("/fs-neterror"):
            # FlareSolverr answering with its browser's error page (a trimmed real one).
            page = (FIXTURES / "flaresolverr" / "chrome-neterror.html").read_text()
            body = {
                "status": "ok",
                "message": "Challenge not detected!",
                "solution": {
                    "url": payload["url"],
                    "status": 200,
                    "headers": {},
                    "response": page,
                    "cookies": [],
                    "userAgent": "",
                },
            }
        else:
            echo = payload.get("postData", "")
            # /fs-elsewhere: the browser was redirected to another site and solved that one.
            elsewhere = payload["url"].endswith("/fs-elsewhere")
            body = {
                "status": "ok",
                "message": "Challenge solved!",
                "solution": {
                    "url": (
                        "http://elsewhere.example/landing"
                        if elsewhere
                        else payload["url"]
                    ),
                    "status": 200,
                    "headers": {},
                    "response": f"<html>solved {payload['cmd']} {echo}</html>",
                    "cookies": [
                        {
                            "domain": "example.com",
                            "expiry": 2139634080,
                            "httpOnly": True,
                            "name": "cf_clearance",
                            "path": "/",
                            "sameSite": "None",
                            "secure": True,
                            "value": "token",
                        }
                    ],
                    "userAgent": "Mozilla/5.0 Chrome/152.0.0.0",
                },
            }
        self._reply(200, json.dumps(body).encode(), "application/json")

    def _reply(
        self,
        status: int,
        body: bytes,
        content_type: str = "text/html",
        headers: dict[str, str] | None = None,
        cookies: list[str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if not getattr(self, "head_only", False):
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(autouse=True)
def no_kakuremino_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dev container loads the developer's .env: its KAKUREMINO_* settings would change
    what tests see."""
    for name in list(os.environ):
        if name.startswith("KAKUREMINO_"):
            monkeypatch.delenv(name)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def tls_site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
    context = CertificateAuthority.load_or_create(None).context_for("127.0.0.1")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def config() -> Config:
    return Config(
        allow_private_targets=True,
        engines={
            "plain": CurlCffiEngineConfig(),
            "browser": CurlCffiEngineConfig(impersonate="chrome"),
        },
        routes=[Route(hosts=["*"], chain=["plain", "browser"])],
    )


class Socks5Server:
    """A minimal SOCKS5 proxy (CONNECT only) that records the targets it was asked for.
    With `credentials`, clients must log in (RFC 1929)."""

    def __init__(self, credentials: tuple[str, str] | None = None):
        self.credentials = credentials
        self.targets: list[str] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        with client:
            _, count = client.recv(2)
            methods = client.recv(count)
            method = 0x02 if self.credentials else 0x00
            if method not in methods:
                client.sendall(b"\x05\xff")
                return
            client.sendall(bytes([5, method]))
            if self.credentials:
                _, user_len = client.recv(2)
                user = client.recv(user_len).decode()
                password = client.recv(client.recv(1)[0]).decode()
                if (user, password) != self.credentials:
                    client.sendall(b"\x01\x01")
                    return
                client.sendall(b"\x01\x00")

            _, command, _, address_type = client.recv(4)
            if command != 0x01:  # only CONNECT
                return
            if address_type == 0x03:  # domain name, resolved here (socks5h)
                host = client.recv(client.recv(1)[0]).decode()
            elif address_type == 0x01:  # IPv4, resolved by the client (socks5)
                host = socket.inet_ntoa(client.recv(4))
            else:
                return
            port = int.from_bytes(client.recv(2), "big")
            self.targets.append(f"{host}:{port}")
            try:
                upstream = socket.create_connection((host, port))
            except OSError:
                # Like a real SOCKS5 server: reply "connection refused" (5).
                client.sendall(b"\x05\x05\x00\x01" + bytes(4) + bytes(2))
                return
            client.sendall(b"\x05\x00\x00\x01" + bytes(4) + bytes(2))
            with upstream:
                _relay(client, upstream)

    def close(self) -> None:
        self.listener.close()


def _relay(a: socket.socket, b: socket.socket) -> None:
    def pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    thread = threading.Thread(target=pump, args=(b, a), daemon=True)
    thread.start()
    pump(a, b)
    thread.join(timeout=5)


@pytest.fixture
def socks5_server() -> Iterator[Callable[..., Socks5Server]]:
    servers: list[Socks5Server] = []

    def start(credentials: tuple[str, str] | None = None) -> Socks5Server:
        server = Socks5Server(credentials=credentials)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def socks5(socks5_server: Callable[..., Socks5Server]) -> Socks5Server:
    return socks5_server()


@pytest.fixture
def socks5_auth(socks5_server: Callable[..., Socks5Server]) -> Socks5Server:
    return socks5_server(("user", "secret"))
