import socket
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kakuremino.api import create_app
from kakuremino.config import Config, load_config
from kakuremino.core import proxy_pool as pool_module
from kakuremino.core.models import FetchRequest
from kakuremino.core.proxy_pool import DnsProxySource, with_credentials
from kakuremino.core.router import AllEnginesFailed, Router
from tests.conftest import Socks5Server

pytestmark = pytest.mark.anyio

ODD_PASSWORD = "p@ss:w/rd#1 %"


def pool_config(pool: dict[str, Any], engine: dict[str, Any] | None = None) -> Config:
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "proxy_pools": {"vpn": pool},
            "engines": {"main": engine or {"type": "curl_cffi", "proxy_pool": "vpn"}},
            "routes": [{"hosts": ["*"], "chain": ["main"]}],
        }
    )


class FakeResolver:
    """Answers each lookup with the next list of IPv4 (and IPv6) addresses."""

    def __init__(self, *answers: list[str]):
        self.answers = list(answers)

    def __call__(self, host: str, port: int | None, **kwargs: Any) -> list[Any]:
        if not self.answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        answer = self.answers.pop(0)
        if not answer:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port or 0),
            )
            for ip in answer
        ]


def resolve(monkeypatch: pytest.MonkeyPatch, *answers: list[str]) -> None:
    monkeypatch.setattr(pool_module, "_getaddrinfo", FakeResolver(*answers))


# --- pool credentials -----------------------------------------------------------------------


def test_with_credentials_encodes() -> None:
    assert (
        with_credentials("socks5://vpn.example:1080", "user", ODD_PASSWORD)
        == "socks5://user:p%40ss%3Aw%2Frd%231%20%25@vpn.example:1080"
    )
    assert with_credentials("socks5://own:pw@h:1", "user", "x") == "socks5://own:pw@h:1"
    assert with_credentials("socks5://h:1", None, None) == "socks5://h:1"


async def test_pool_credentials_reach_the_proxy(
    site: str, socks5_server: Callable[..., Socks5Server]
) -> None:
    server = socks5_server(("vpn user", ODD_PASSWORD))
    config = pool_config(
        {
            "username": "vpn user",
            "password": ODD_PASSWORD,
            "sources": [{"urls": [f"socks5h://127.0.0.1:{server.port}"]}],
        }
    )
    result = await Router(config).fetch(
        FetchRequest.model_validate({"url": f"{site}/ok"})
    )

    assert result.response.status == 200
    assert result.attempts[0].proxy == f"socks5h://127.0.0.1:{server.port}"


@pytest.mark.parametrize(
    "pool, engine, error",
    [
        (
            {"username": "u", "sources": [{"urls": ["socks5://h:1"]}]},
            None,
            "both username and password",
        ),
        (
            {"username": "u", "password": "p", "sources": [{"urls": ["socks5://h:1"]}]},
            {"type": "flaresolverr", "url": "http://fs:8191", "proxy_pool": "vpn"},
            "has credentials",
        ),
        (
            {"sources": [{"dns": "socks5h://h:1"}]},
            {"type": "flaresolverr", "url": "http://fs:8191", "proxy_pool": "vpn"},
            "supports http://, socks4:// and socks5://",
        ),
        ({"sources": [{"dns": "h:1080"}]}, None, "not a proxy URL"),
        (
            {"sources": [{"dns": "socks5://h:1", "refresh_minutes": 0}]},
            None,
            "refresh_minutes",
        ),
    ],
    ids=[
        "username-only",
        "flaresolverr-credentials",
        "flaresolverr-socks5h",
        "no-scheme",
        "refresh-zero",
    ],
)
def test_validation(
    monkeypatch: pytest.MonkeyPatch,
    pool: dict[str, Any],
    engine: dict[str, Any] | None,
    error: str,
) -> None:
    resolve(monkeypatch, ["10.0.0.1"])
    with pytest.raises(ValidationError, match=error):
        pool_config(pool, engine)


# --- the dns source -------------------------------------------------------------------------


def test_one_proxy_per_address(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve(
        monkeypatch, ["10.0.0.1", "10.0.0.2"], ["10.0.0.2", "10.0.0.3"], ["10.0.0.1"]
    )
    source = DnsProxySource("socks5://u:p@proxy.example:1080", 60, ipv6=False)
    source.refresh()

    assert [p.url for p in source.proxies] == [
        "socks5://u:p@10.0.0.1:1080",
        "socks5://u:p@10.0.0.2:1080",
        "socks5://u:p@10.0.0.3:1080",
    ]
    assert source.proxies[0].label == "socks5://proxy.example:1080 (10.0.0.1)"


def test_refresh_keeps_last_answers_one_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve(
        monkeypatch,
        *[["10.0.0.1", "10.0.0.2"]] * 3,  # first refresh
        *[["10.0.0.3"]] * 3,  # second: .1 and .2 kept one more cycle
        *[["10.0.0.3"]] * 3,  # third: they're gone
    )
    source = DnsProxySource("socks5://proxy.example:1080", 60, ipv6=False)

    source.refresh()
    source.refresh()
    assert len(source.proxies) == 3
    source.refresh()
    assert [p.url for p in source.proxies] == ["socks5://10.0.0.3:1080"]


def test_failed_refresh_keeps_the_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve(monkeypatch, *[["10.0.0.1"]] * 3, [], [], [])
    source = DnsProxySource("socks5://proxy.example:1080", 60, ipv6=False)

    source.refresh()
    source.refresh()

    assert [p.url for p in source.proxies] == ["socks5://10.0.0.1:1080"]


def test_ipv6_only_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [["10.0.0.1", "2001:db8::1"]] * 3
    resolve(monkeypatch, *answers, *answers)
    v4 = DnsProxySource("socks5://proxy.example:1080", 60, ipv6=False)
    both = DnsProxySource("socks5://proxy.example:1080", 60, ipv6=True)
    v4.refresh()
    both.refresh()

    assert [p.url for p in v4.proxies] == ["socks5://10.0.0.1:1080"]
    assert [p.url for p in both.proxies] == [
        "socks5://10.0.0.1:1080",
        "socks5://[2001:db8::1]:1080",
    ]


async def test_unresolvable_at_startup_means_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolve(monkeypatch)  # every lookup fails
    router = Router(pool_config({"sources": [{"dns": "socks5://proxy.example:1080"}]}))

    with pytest.raises(AllEnginesFailed, match="no usable proxy"):
        await router.fetch(FetchRequest.model_validate({"url": "http://example.com/"}))


@pytest.fixture
def socks5_localhost(socks5: Socks5Server) -> Iterator[str]:
    yield f"socks5h://localhost:{socks5.port}"


async def test_real_resolution_and_fetch(site: str, socks5_localhost: str) -> None:
    router = Router(pool_config({"sources": [{"dns": socks5_localhost}]}))
    result = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    port = socks5_localhost.rsplit(":", 1)[1]
    assert result.response.status == 200
    assert result.attempts[0].proxy == f"socks5h://localhost:{port} (127.0.0.1)"


def test_engines_endpoint_and_lifespan(socks5_localhost: str) -> None:
    config = pool_config(
        {"username": "u", "password": "secret", "sources": [{"dns": socks5_localhost}]}
    )
    with TestClient(create_app(config)) as client:  # starts and stops the refresh task
        pool = client.get("/api/v1/engines").json()["proxy_pools"]["vpn"]

    port = socks5_localhost.rsplit(":", 1)[1]
    assert pool == {"size": 1, "proxies": [f"socks5h://localhost:{port} (127.0.0.1)"]}


def test_pool_settings_from_named_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolve(monkeypatch, ["10.0.0.7"])
    monkeypatch.setenv("MY_VPN_USER", "vpn user")
    monkeypatch.setenv("MY_VPN_PASS", ODD_PASSWORD)
    monkeypatch.setenv("KAKUREMINO_PROXY_POOLS__VPN__USERNAME", "env://MY_VPN_USER")
    monkeypatch.setenv("KAKUREMINO_PROXY_POOLS__VPN__PASSWORD", "env://MY_VPN_PASS")
    monkeypatch.setenv(
        "KAKUREMINO_PROXY_POOLS__VPN__SOURCES",
        '[{"dns": "socks5://proxy.example:1080"}]',
    )
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__PROXY_POOL", "vpn")

    router = Router(load_config())

    [proxy] = router.pools["vpn"].current()
    assert proxy.url == "socks5://vpn%20user:p%40ss%3Aw%2Frd%231%20%25@10.0.0.7:1080"
    assert proxy.label == "socks5://proxy.example:1080 (10.0.0.7)"
