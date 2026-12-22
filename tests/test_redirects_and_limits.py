import json
import logging
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

import pytest
from curl_cffi.requests import AsyncSession, Response
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.config import Config, LimitsConfig, ProxyConfig, Route
from kakuremino.core import safety
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.core.safety import Target, TargetNotAllowed
from kakuremino.engines.curl_cffi_engine import (
    CurlCffiEngine,
    CurlCffiEngineConfig,
    _is_public_ip,
)
from kakuremino.forward_proxy import ForwardProxy

pytestmark = pytest.mark.anyio


def plain_router() -> Router:
    return Router(
        Config(
            allow_private_targets=True,
            engines={"plain": CurlCffiEngineConfig()},
            routes=[Route(hosts=["*"], chain=["plain"])],
        )
    )


# --- redirects ----------------------------------------------------------------------------------


async def test_credentials_are_not_sent_to_another_origin(site: str) -> None:
    request = FetchRequest.model_validate(
        {
            "url": f"{site}/redirect-to-localhost",
            "headers": {
                "Authorization": "Bearer secret",
                "Cookie": "session=1",
                "X-Custom": "keep",
            },
        }
    )
    result = await plain_router().fetch(request)

    assert result.response.url.startswith("http://localhost:")
    assert json.loads(result.response.body) == {
        "Authorization": "-",
        "Cookie": "-",
        "X-Custom": "keep",
    }


async def test_credentials_stay_within_the_origin(site: str) -> None:
    port = site.rsplit(":", 1)[1]
    request = FetchRequest.model_validate(
        {
            "url": f"http://localhost:{port}/redirect-to-localhost",
            "headers": {"Authorization": "Bearer secret", "Cookie": "session=1"},
        }
    )
    result = await plain_router().fetch(request)

    assert json.loads(result.response.body) == {
        "Authorization": "Bearer secret",
        "Cookie": "session=1",
        "X-Custom": "-",
    }


async def test_a_location_without_a_redirect_status_is_not_followed(
    site: str,
) -> None:
    request = FetchRequest.model_validate(
        {"url": f"{site}/redirect-post/201", "method": "POST", "body": "a=1"}
    )
    result = await plain_router().fetch(request)

    assert (result.response.status, result.response.url) == (
        201,
        f"{site}/redirect-post/201",
    )


async def test_redirect_host_is_checked_as_curl_reads_it(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # "%6cocalhost" is localhost to curl. Here localhost resolves to a private address, while the
    # site (127.0.0.1) counts as public: the check must see "localhost" and refuse the hop.
    real_resolve = safety._resolve

    async def resolve(host: str, port: int) -> list[tuple[object, ...]]:
        if host == "localhost":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port))]
        return await real_resolve(host, port)

    monkeypatch.setattr(safety, "_resolve", resolve)
    monkeypatch.setattr(safety, "_is_public", lambda address: address != "10.0.0.1")

    with pytest.raises(TargetNotAllowed, match="localhost resolves to a non-public"):
        await Router(
            Config(engines={"plain": CurlCffiEngineConfig()}, routes=[])
        ).fetch(
            FetchRequest.model_validate(
                {"url": f"{site}/redirect-encoded", "engines": ["plain"]}
            )
        )


async def test_redirect_goes_to_the_checked_url(site: str) -> None:
    result = await plain_router().fetch(
        FetchRequest.model_validate({"url": f"{site}/redirect-encoded"})
    )

    port = site.rsplit(":", 1)[1]
    assert (result.response.status, result.response.url) == (
        200,
        f"http://localhost:{port}/ok",
    )


@pytest.mark.parametrize("path", ["/redirect-bad-port", "/redirect-bracketed-ipv4"])
async def test_redirect_to_an_invalid_url_is_refused(site: str, path: str) -> None:
    with pytest.raises(TargetNotAllowed, match="invalid URL|not a valid URL"):
        await plain_router().fetch(FetchRequest.model_validate({"url": site + path}))


async def test_redirect_to_a_host_curl_refuses_fails_the_engine(site: str) -> None:
    with pytest.raises(AllEnginesFailed, match="plain"):
        await plain_router().fetch(
            FetchRequest.model_validate({"url": f"{site}/redirect-bad-host"})
        )


def unpinned_router(port: int, monkeypatch: pytest.MonkeyPatch) -> Router:
    """A check whose pin doesn't match the name curl connects to, so curl resolves the name itself
    and reaches the fake site at 127.0.0.1, not the checked 203.0.113.9."""

    async def check(url: str, allow_private: bool) -> Target:
        return Target("pin-for-another-name.example", port, "203.0.113.9")

    monkeypatch.setattr("kakuremino.engines.curl_cffi_engine.check_target", check)
    return Router(Config(engines={"plain": CurlCffiEngineConfig()}, routes=[]))


async def test_a_connection_to_a_non_public_address_is_refused(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = unpinned_router(int(site.rsplit(":", 1)[1]), monkeypatch)

    with pytest.raises(TargetNotAllowed, match="reached at a non-public address"):
        await router.fetch(
            FetchRequest.model_validate({"url": f"{site}/ok", "engines": ["plain"]})
        )


async def test_another_public_address_than_the_one_checked_is_fine(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # DNS round robin, or a connection reused from an earlier hop: every address the check saw is
    # public, so whichever curl reaches is too. (The fake site's 127.0.0.1 plays a public one here.)
    router = unpinned_router(int(site.rsplit(":", 1)[1]), monkeypatch)
    monkeypatch.setattr(
        "kakuremino.engines.curl_cffi_engine.is_public_address",
        lambda address: address == "127.0.0.1",
    )

    result = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/ok", "engines": ["plain"]})
    )

    assert result.response.status == 200


@pytest.mark.parametrize(
    ("connected", "public"),
    [
        ("1.1.1.1", True),
        ("2606:4700:4700::1111", True),
        ("10.0.0.1", False),
        ("", False),
    ],
)
def test_the_connected_address_must_be_public(connected: str, public: bool) -> None:
    # An empty or unreadable address from curl is refused, not waved through.
    assert _is_public_ip(connected) is public


# --- caller headers -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"X-A": "1\r\n\r\nGET http://10.0.0.5/admin HTTP/1.1"},
        {"X-A": "1\nX-B: 2"},
        {"X-A": "nul\0"},
        {"X A": "space in the name"},
        {"X-A\r\nX-B": "1"},
    ],
)
def test_headers_with_line_breaks_are_refused(headers: dict[str, str]) -> None:
    with TestClient(create_app(Config(allow_private_targets=True))) as client:
        response = client.post(
            "/api/v1/fetch", json={"url": "http://127.0.0.1/", "headers": headers}
        )

    assert response.status_code == 422


async def test_framing_headers_are_set_by_curl(site: str) -> None:
    request = FetchRequest.model_validate(
        {
            "url": f"{site}/echo-headers",
            "headers": {
                "Content-Length": "0",
                "Transfer-Encoding": "chunked",
                "Expect": "100-continue",
                "Host": "internal.example",
                "X-Custom": "kept",
            },
        }
    )
    result = await plain_router().fetch(request)

    seen = json.loads(result.response.body)
    assert seen["host"] == site.removeprefix("http://")
    assert "content-length" not in seen
    assert "transfer-encoding" not in seen
    assert "expect" not in seen
    assert seen["x-custom"] == "kept"


async def test_impersonation_sends_the_browsers_own_client_hints(site: str) -> None:
    router = Router(
        Config(
            allow_private_targets=True,
            engines={"browser": CurlCffiEngineConfig(impersonate="chrome")},
            routes=[Route(hosts=["*"], chain=["browser"])],
        )
    )
    request = FetchRequest.model_validate(
        {
            "url": f"{site}/echo-headers",
            "headers": {
                "Sec-Ch-Ua": "caller",
                "Sec-Fetch-Site": "caller",
                "X-Custom": "kept",
            },
        }
    )
    seen = json.loads((await router.fetch(request)).response.body)

    assert seen.get("sec-ch-ua") != "caller"
    assert seen.get("sec-fetch-site") != "caller"
    assert seen["x-custom"] == "kept"


async def test_redirect_limit(site: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    real_send = CurlCffiEngine._send

    async def send(
        self: CurlCffiEngine, session: AsyncSession, url: str, *args: Any
    ) -> Response:
        sent.append(url)
        return await real_send(self, session, url, *args)

    monkeypatch.setattr(CurlCffiEngine, "_send", send)
    with pytest.raises(AllEnginesFailed, match="more than 10 redirects"):
        await plain_router().fetch(
            FetchRequest.model_validate({"url": f"{site}/redirect-loop"})
        )
    assert len(sent) == 11  # the request and ten redirects followed


async def test_response_limit_is_exact(site: str) -> None:
    router = Router(
        Config(
            allow_private_targets=True,
            engines={"plain": CurlCffiEngineConfig(max_response_mb=1)},
            routes=[Route(hosts=["*"], chain=["plain"])],
        )
    )

    full = await router.fetch(FetchRequest.model_validate({"url": f"{site}/big/{MB}"}))
    assert len(full.response.body) == MB
    with pytest.raises(AllEnginesFailed, match=r"(?i)maximum (allowed )?file size"):
        await router.fetch(FetchRequest.model_validate({"url": f"{site}/big/{MB + 1}"}))


@pytest.mark.parametrize(
    "status, expected",
    [
        (301, b"GET"),
        (302, b"GET"),
        (303, b"GET"),
        (307, b"POST a=1"),
        (308, b"POST a=1"),
    ],
)
async def test_post_redirects(site: str, status: int, expected: bytes) -> None:
    request = FetchRequest.model_validate(
        {"url": f"{site}/redirect-post/{status}", "method": "POST", "body": "a=1"}
    )
    result = await plain_router().fetch(request)

    assert result.response.body == expected


# --- forward proxy errors -----------------------------------------------------------------------


MB = 1024 * 1024


def proxy_config(
    allow_private_targets: bool = True, limits: LimitsConfig | None = None
) -> Config:
    return Config(
        allow_private_targets=allow_private_targets,
        proxy=ProxyConfig(enabled=True, host="127.0.0.1", port=0),
        limits=limits or LimitsConfig(),
        engines={"plain": CurlCffiEngineConfig(verify=False)},
        routes=[Route(hosts=["*"], chain=["plain"])],
    )


def raw_request(port: int, data: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(data)
        return sock.recv(4096)


def test_request_body_too_large(site: str) -> None:
    config = proxy_config(limits=LimitsConfig(request_body_mb=1))
    with TestClient(create_app(config)) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        body = b"x" * (MB + 1)
        reply = raw_request(
            port,
            f"POST {site}/form HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + body,
        )

    assert reply.startswith(b"HTTP/1.1 413")


def hold_connections(proxy: ForwardProxy, count: int) -> list[socket.socket]:
    sockets = [
        socket.create_connection(("127.0.0.1", proxy.port), timeout=10)
        for _ in range(count)
    ]
    deadline = time.monotonic() + 5
    while proxy.connections < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert proxy.connections == count
    return sockets


def assert_refused(reply: bytes) -> None:
    assert reply.startswith(b"HTTP/1.1 503")
    assert b"\r\ncontent-length: 0\r\n" in reply.lower()
    assert reply.endswith(b"\r\n\r\n")


def test_connections_over_the_limit_are_refused() -> None:
    config = proxy_config(limits=LimitsConfig(proxy_connections=2))
    with TestClient(create_app(config)) as client:
        proxy = client.app.state.proxy  # type: ignore[attr-defined]
        held = hold_connections(proxy, 2)
        try:
            assert_refused(raw_request(proxy.port, b""))
        finally:
            for sock in held:
                sock.close()

        deadline = time.monotonic() + 5
        while proxy.connections > 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert proxy.connections == 0


@pytest.mark.parametrize("limit", [1, 2])
def test_connections_per_client_are_limited(limit: int) -> None:
    config = proxy_config(limits=LimitsConfig(proxy_connections_per_client=limit))
    with TestClient(create_app(config)) as client:
        proxy = client.app.state.proxy  # type: ignore[attr-defined]
        held = hold_connections(proxy, limit)
        try:
            # The same client: refused, though the instance has room for more.
            assert_refused(raw_request(proxy.port, b""))
            # Another client address on the loopback network: its own count.
            with socket.create_connection(
                ("127.0.0.1", proxy.port), timeout=10, source_address=("127.0.0.2", 0)
            ) as other:
                other.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                assert other.recv(4096).startswith(b"HTTP/1.1 400")
        finally:
            for sock in held:
                sock.close()

        deadline = time.monotonic() + 5
        while proxy.per_client and time.monotonic() < deadline:
            time.sleep(0.01)
        assert proxy.per_client == {}


def test_a_silent_connection_is_closed_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kakuremino.forward_proxy.FIRST_HEAD_TIMEOUT", 0.2)
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            started = time.monotonic()
            assert sock.recv(1) == b""
            assert time.monotonic() - started < 3


@pytest.mark.parametrize(
    "head",
    [
        "HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nTransfer-Encoding: chunked",
        # HTTP/1.0 needs no Host: the framing headers can be the only ones.
        "HTTP/1.0\r\nContent-Length: 0\r\nTransfer-Encoding: chunked",
    ],
    ids=["with-host", "only-framing-headers"],
)
def test_content_length_with_transfer_encoding_is_refused(site: str, head: str) -> None:
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        reply = raw_request(
            port,
            f"POST {site}/form {head}\r\n\r\n5\r\nhello\r\n0\r\n\r\n".encode(),
        )

    assert reply.startswith(b"HTTP/1.1 400")


def exchange(port: int, data: bytes) -> tuple[bytes, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(data)
        reply = b""
        while chunk := sock.recv(65536):
            reply += chunk
    head, _, body = reply.partition(b"\r\n\r\n")
    return head, body


def test_hop_by_hop_headers_stay_with_the_proxy(site: str) -> None:
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        head, body = exchange(
            port,
            f"GET {site}/echo-headers HTTP/1.1\r\nHost: x\r\nConnection: close\r\n"
            "Proxy-Authorization: Basic eDp5\r\nKeep-Alive: 5\r\n"
            "X-Repeated: a\r\nX-Repeated: b\r\n\r\n".encode(),
        )

    assert head.startswith(b"HTTP/1.1 200")
    seen = json.loads(body)
    assert "proxy-authorization" not in seen
    assert "keep-alive" not in seen
    assert seen["x-repeated"] == "a, b"


def test_request_the_engines_cant_take_is_refused(site: str) -> None:
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        head, body = exchange(
            port,
            f"get {site}/ok HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode(),
        )

    assert head.startswith(b"HTTP/1.1 400")
    assert body.startswith(b"Kakuremino: invalid request")


def test_engines_failing_is_a_bad_gateway() -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{closed.getsockname()[1]}/"
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        head, body = exchange(
            port, f"GET {url} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode()
        )

    assert head.startswith(b"HTTP/1.1 502")
    # The engines' errors, not a generic one.
    assert body.startswith(b"Kakuremino: plain: ")


def test_a_closed_connection_logs_no_error(
    site: str, caplog: pytest.LogCaptureFixture
) -> None:
    with TestClient(create_app(proxy_config())) as client:
        proxy = client.app.state.proxy  # type: ignore[attr-defined]
        # The client waits for the proxy to close first, the usual order with Connection: close.
        head, _ = exchange(
            proxy.port,
            f"GET {site}/ok HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode(),
        )
        deadline = time.monotonic() + 5
        while proxy.connections > 0 and time.monotonic() < deadline:
            time.sleep(0.01)

    assert head.startswith(b"HTTP/1.1 200")
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_invalid_connect_target() -> None:
    with TestClient(create_app(proxy_config())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        reply = raw_request(port, b"CONNECT nonsense HTTP/1.1\r\nHost: x\r\n\r\n")

    assert reply.startswith(b"HTTP/1.1 400")


def test_private_target_refused_over_https(tls_site: str) -> None:
    with TestClient(create_app(proxy_config(allow_private_targets=False))) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        context = ssl.create_default_context()
        context.load_verify_locations(cadata=client.get("/api/v1/ca.pem").text)
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": f"http://127.0.0.1:{port}"}),
            urllib.request.HTTPSHandler(context=context),
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            opener.open(f"{tls_site}/ok", timeout=10)
        # Read and close before the app stops, so it doesn't wait for this connection.
        with error.value:
            body = error.value.read()

    assert error.value.code == 403
    assert b"non-public address" in body


@pytest.mark.parametrize(
    "path", ["/api/v1/fetch", "/flaresolverr/v1"], ids=["fetch", "flaresolverr"]
)
def test_request_body_over_the_limit_is_refused(path: str, config: Config) -> None:
    config.limits = LimitsConfig(request_body_mb=1)
    too_big = b"x" * (MB + 1)
    with TestClient(create_app(config)) as client:
        response = client.post(
            path, content=too_big, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 413


@pytest.mark.anyio
@pytest.mark.parametrize("page", ["big", "big-unsized"])
async def test_response_over_the_limit_fails(
    site: str, page: str, config: Config
) -> None:
    for engine in config.engines.values():
        engine.max_response_mb = 1
    router = Router(config)

    small = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/{page}/1000"})
    )
    assert small.response.body == b"x" * 1000
    with pytest.raises(AllEnginesFailed, match=r"(?i)maximum (allowed )?file size"):
        await router.fetch(
            FetchRequest.model_validate({"url": f"{site}/{page}/{MB + 100_000}"})
        )
