import copy
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from curl_cffi.requests.exceptions import RequestException
from pydantic import ValidationError

from kakuremino.config import Config
from kakuremino.core import proxy_pool as pool_module
from kakuremino.core.proxy_pool import NordVpnProxySource
from kakuremino.core.router import Router

# A trimmed copy of NordVPN's real server list (7 of its 57 SOCKS5 servers, 2026-12-11).
SERVERS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "nordvpn" / "servers.json").read_text()
)


# The same for its HTTPS proxy servers (7 of 6,728, fields as Kakuremino requests them, 2026-12-13).
HTTPS_SERVERS: list[dict[str, Any]] = json.loads(
    (
        Path(__file__).parent / "fixtures" / "nordvpn" / "servers-proxy-ssl.json"
    ).read_text()
)


def serve(monkeypatch: pytest.MonkeyPatch, servers: Any) -> list[str]:
    """Answer the server list with `servers`; returns the technologies asked for."""
    asked: list[str] = []

    def fetch(technology: str) -> Any:
        asked.append(technology)
        if isinstance(servers, Exception):
            raise servers
        return servers

    monkeypatch.setattr(pool_module, "_fetch_nordvpn_servers", fetch)
    return asked


def source(
    countries: list[str] | None = None, max_load: int = 50
) -> NordVpnProxySource:
    return NordVpnProxySource("user", "p@ss", countries or [], max_load, 60)


def hostnames(source: NordVpnProxySource) -> list[str]:
    return [
        p.label.removeprefix("socks5h://").removesuffix(":1080") for p in source.proxies
    ]


def test_servers_sorted_by_load(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, SERVERS)
    nord = source()
    nord.refresh()

    assert hostnames(nord) == [
        "socks-us56.nordvpn.com",  # load 4
        "socks-us55.nordvpn.com",
        "socks-se8.nordvpn.com",
        "socks-nl3.nordvpn.com",
        "socks-se10.nordvpn.com",
        "socks-se9.nordvpn.com",
        "socks-us57.nordvpn.com",  # load 39
    ]
    assert nord.proxies[0].url == "socks5h://user:p%40ss@socks-us56.nordvpn.com:1080"
    assert nord.proxies[0].label == "socks5h://socks-us56.nordvpn.com:1080"


def test_country_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, SERVERS)
    nord = source(countries=["SE"])
    nord.refresh()

    assert hostnames(nord) == [
        "socks-se8.nordvpn.com",
        "socks-se10.nordvpn.com",
        "socks-se9.nordvpn.com",
    ]


def test_max_load_with_fallback_to_all(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, SERVERS)
    light, none_light = source(max_load=15), source(max_load=1)
    light.refresh()
    none_light.refresh()

    assert hostnames(light) == [
        "socks-us56.nordvpn.com",
        "socks-us55.nordvpn.com",
        "socks-se8.nordvpn.com",
    ]
    assert len(none_light.proxies) == 7  # none at or below 1 %: use them all


def test_offline_and_odd_entries_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = copy.deepcopy(SERVERS[:3])
    servers[0]["status"] = "offline"
    # First, so a mutant that stops at an odd entry can't pass.
    servers.insert(0, {"hostname": "socks-xx1.nordvpn.com"})  # fields missing
    servers.append({**servers[1], "hostname": "socks-xx2.nordvpn.com", "load": "high"})
    servers.append({**servers[1], "hostname": "socks-xx3.nordvpn.com", "locations": []})
    serve(monkeypatch, servers)
    nord = source()
    nord.refresh()

    assert hostnames(nord) == ["socks-nl3.nordvpn.com", "socks-us57.nordvpn.com"]


@pytest.mark.parametrize("protocol", ["socks5", "https"])
def test_hostnames_that_could_point_elsewhere_are_skipped(
    monkeypatch: pytest.MonkeyPatch, protocol: str
) -> None:
    # The service credentials go to these hosts: only names NordVPN's own form gets through.
    first = (SERVERS if protocol == "socks5" else HTTPS_SERVERS)[0]
    servers = [
        {**copy.deepcopy(first), "hostname": hostname}
        for hostname in [
            "evil.example",
            "evil.example#.nordvpn.com",
            "evil/.nordvpn.com",
            "3405803781#.nordvpn.com",
            "se1.nordvpn.com.evil.example",
        ]
    ]
    servers.append(copy.deepcopy(first))  # Last: a skipped name doesn't end the list.
    serve(monkeypatch, servers)
    nord = NordVpnProxySource("user", "pw", [], 100, 60, protocol)
    nord.refresh()

    assert len(nord.proxies) == 1
    assert first["hostname"].removesuffix(".nordvpn.com") in nord.proxies[0].label


@pytest.mark.parametrize(
    "failure",
    [RequestException("timeout"), ValueError("not JSON")],
    ids=["request", "json"],
)
def test_failed_refresh_keeps_the_proxies(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    serve(monkeypatch, SERVERS)
    nord = source()
    nord.refresh()
    serve(monkeypatch, failure)
    nord.refresh()

    assert len(nord.proxies) == 7


@pytest.mark.parametrize(
    "answer",
    [{"error": "?"}, None, [{**server, "status": "offline"} for server in SERVERS]],
    ids=["object", "null", "all-offline"],
)
def test_an_answer_without_usable_servers_keeps_the_previous_proxies(
    monkeypatch: pytest.MonkeyPatch, answer: Any, caplog: pytest.LogCaptureFixture
) -> None:
    serve(monkeypatch, SERVERS)
    nord = source()
    nord.refresh()
    before = list(nord.proxies)
    serve(monkeypatch, answer)
    with caplog.at_level(logging.WARNING):
        nord.refresh()

    assert nord.proxies == before
    assert "no usable servers; keeping the previous proxies" in caplog.text


def nord_config(pool: dict[str, Any], engine: dict[str, Any] | None = None) -> Config:
    return Config.model_validate(
        {
            "proxy_pools": {"nord": pool},
            "engines": {"vpn": engine or {"type": "curl_cffi", "proxy_pool": "nord"}},
            "routes": [{"hosts": ["*"], "chain": ["vpn"]}],
        }
    )


def test_pool_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, SERVERS)
    config = nord_config(
        {
            "username": "user",
            "password": "secret",
            "sources": [{"nordvpn": {"countries": ["se"], "max_load": 20}}],
            "refusal_scope": "pool",
        }
    )
    pool = Router(config).pools["nord"]

    assert [p.label for p in pool.current()] == ["socks5h://socks-se8.nordvpn.com:1080"]
    assert pool.refusal_scope == "pool"


@pytest.mark.parametrize(
    "pool, engine, error",
    [
        (
            {"sources": [{"nordvpn": {}}]},
            None,
            "needs the pool's username and password",
        ),
        (
            {
                "username": "u",
                "password": "p",
                "sources": [{"nordvpn": {"countries": ["NLD"]}}],
            },
            None,
            "two-letter country code",
        ),
        (
            {"username": "u", "password": "p", "sources": [{"nordvpn": {}}]},
            {"type": "flaresolverr", "url": "http://fs:8191", "proxy_pool": "nord"},
            "has credentials",
        ),
    ],
    ids=["no-credentials", "three-letter-country", "flaresolverr-credentials"],
)
def test_validation(
    monkeypatch: pytest.MonkeyPatch,
    pool: dict[str, Any],
    engine: dict[str, Any] | None,
    error: str,
) -> None:
    serve(monkeypatch, SERVERS)
    with pytest.raises(ValidationError, match=error):
        nord_config(pool, engine)


def test_https_proxy_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = serve(monkeypatch, HTTPS_SERVERS)
    nord = NordVpnProxySource("user", "p@ss", [], 50, 60, "https")
    nord.refresh()

    assert asked == ["proxy_ssl"]
    assert [p.label for p in nord.proxies] == [
        "https://us13201.proxy.nordvpn.com:89",  # load 9
        "https://ca2245.proxy.nordvpn.com:89",
        "https://br161.proxy.nordvpn.com:89",  # load 13, ties by hostname
        "https://de1545.proxy.nordvpn.com:89",
        "https://se575.proxy.nordvpn.com:89",
        "https://uk6219.proxy.nordvpn.com:89",
        "https://jp1275.proxy.nordvpn.com:89",  # load 18
    ]
    assert nord.proxies[0].url == "https://user:p%40ss@us13201.proxy.nordvpn.com:89"


def test_socks5_asks_for_the_socks_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = serve(monkeypatch, SERVERS)
    source().refresh()

    assert asked == ["socks"]


def test_https_skips_hostnames_that_do_not_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    odd = copy.deepcopy(HTTPS_SERVERS[:1])
    for hostname in ["se1.example.org", "a.b.nordvpn.com", ".nordvpn.com"]:
        odd.append({**copy.deepcopy(HTTPS_SERVERS[0]), "hostname": hostname})
    serve(monkeypatch, odd)
    nord = NordVpnProxySource("user", "pw", [], 50, 60, "https")
    nord.refresh()

    assert [p.label for p in nord.proxies] == ["https://us13201.proxy.nordvpn.com:89"]


def test_https_pool_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, HTTPS_SERVERS)
    config = nord_config(
        {
            "username": "user",
            "password": "secret",
            "sources": [{"nordvpn": {"protocol": "https", "countries": ["DE", "se"]}}],
        }
    )

    assert [p.label for p in Router(config).pools["nord"].current()] == [
        "https://de1545.proxy.nordvpn.com:89",
        "https://se575.proxy.nordvpn.com:89",
    ]


def test_unknown_protocol_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, SERVERS)
    with pytest.raises(ValidationError, match="protocol"):
        nord_config(
            {
                "username": "u",
                "password": "p",
                "sources": [{"nordvpn": {"protocol": "http"}}],
            }
        )


def test_a_server_list_over_the_limit_is_refused(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pool_module, "NORDVPN_API", f"{site}/big/4096")
    monkeypatch.setattr(pool_module, "MAX_NORDVPN_BYTES", 1024)

    with pytest.raises(RequestException, match="Maximum file size exceeded"):
        pool_module._fetch_nordvpn_servers("socks")
