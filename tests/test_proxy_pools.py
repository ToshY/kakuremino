import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kakuremino.api import create_app
from kakuremino.config import Config, load_config
from kakuremino.core.models import FetchRequest
from kakuremino.core.proxy_pool import check_proxy_url, with_credentials
from kakuremino.core.router import Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from tests.conftest import FakeSite, Socks5Server

pytestmark = pytest.mark.anyio


@pytest.fixture
def three_proxies(
    socks5_server: Callable[..., Socks5Server],
) -> list[Socks5Server]:
    return [socks5_server() for _ in range(3)]


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def pool_config(urls: list[str], chain: list[str] | None = None) -> Config:
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "proxy_pools": {"vpn": {"sources": [{"urls": urls}]}},
            "engines": {
                "pooled": {"type": "curl_cffi", "proxy_pool": "vpn"},
                "plain": {"type": "curl_cffi"},
            },
            "routes": [{"hosts": ["*"], "chain": chain or ["pooled"]}],
        }
    )


async def test_requests_spread_over_the_pool(
    site: str, three_proxies: list[Socks5Server]
) -> None:
    urls = [f"socks5h://127.0.0.1:{s.port}" for s in three_proxies]
    config = pool_config(urls)
    config.proxy_pools["vpn"].rotation = "round_robin"
    router = Router(config)

    results = [
        await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))
        for _ in range(3)
    ]

    assert [r.attempts[0].proxy for r in results] == urls
    assert all(r.response.body == b"<html>real page</html>" for r in results)
    assert all(server.targets for server in three_proxies)


async def test_credentials_stay_out_of_labels(
    site: str, socks5_auth: Socks5Server
) -> None:
    router = Router(
        pool_config([f"socks5h://user:secret@127.0.0.1:{socks5_auth.port}"])
    )
    result = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    assert result.response.status == 200
    assert result.attempts[0].proxy == f"socks5h://127.0.0.1:{socks5_auth.port}"


async def test_dead_proxy_fails_the_attempt_and_the_chain_moves_on(site: str) -> None:
    dead = f"socks5h://127.0.0.1:{closed_port()}"
    router = Router(pool_config([dead], chain=["pooled", "plain"]))
    result = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    first, second = result.attempts
    assert (first.engine, first.proxy, first.status) == ("pooled", dead, None)
    assert first.error
    assert (second.engine, second.proxy, second.status) == ("plain", None, 200)


def test_engines_endpoint_lists_pools_without_credentials(
    socks5_auth: Socks5Server,
) -> None:
    url = f"socks5h://user:secret@127.0.0.1:{socks5_auth.port}"
    with TestClient(create_app(pool_config([url]))) as client:
        data = client.get("/api/v1/engines").json()

    assert data["proxy_pools"] == {
        "vpn": {"size": 1, "proxies": [f"socks5h://127.0.0.1:{socks5_auth.port}"]}
    }
    assert "secret" not in str(data)


async def test_flaresolverr_engine_uses_the_pool(site: str) -> None:
    config = Config.model_validate(
        {
            "proxy_pools": {
                "open": {"sources": [{"urls": ["socks5://10.0.0.5:1080"]}]}
            },
            "engines": {
                "solver": {"type": "flaresolverr", "url": site, "proxy_pool": "open"}
            },
            "routes": [{"hosts": ["*"], "chain": ["solver"]}],
        }
    )
    FakeSite.solver_payloads.clear()
    result = await Router(config).fetch(
        FetchRequest.model_validate({"url": "https://example.com/"})
    )

    assert FakeSite.solver_payloads[-1]["proxy"] == {"url": "socks5://10.0.0.5:1080"}
    assert result.attempts[0].proxy == "socks5://10.0.0.5:1080"


@pytest.mark.parametrize(
    "engine, pool_urls, error",
    [
        (
            {"type": "curl_cffi", "proxy": "socks5://a:1080", "proxy_pool": "vpn"},
            ["socks5://b:1080"],
            "either proxy or proxy_pool",
        ),
        (
            {"type": "curl_cffi", "proxy_pool": "nope"},
            ["socks5://b:1080"],
            "unknown proxy pool",
        ),
        ({"type": "curl_cffi", "proxy_pool": "vpn"}, ["ftp://b:21"], "not a proxy URL"),
        ({"type": "curl_cffi", "proxy_pool": "vpn"}, ["b:1080"], "not a proxy URL"),
        (
            {"type": "flaresolverr", "url": "http://fs:8191", "proxy_pool": "vpn"},
            ["socks5://user:pass@b:1080"],
            "credentials",
        ),
        (
            {"type": "flaresolverr", "url": "http://fs:8191", "proxy_pool": "vpn"},
            ["socks5h://b:1080"],
            "supports http://, socks4:// and socks5://",
        ),
    ],
    ids=[
        "proxy-and-pool",
        "unknown-pool",
        "ftp",
        "no-scheme",
        "flaresolverr-credentials",
        "flaresolverr-socks5h",
    ],
)
def test_pool_validation(
    engine: dict[str, str], pool_urls: list[str], error: str
) -> None:
    with pytest.raises(ValidationError, match=error):
        Config.model_validate(
            {
                "proxy_pools": {"vpn": {"sources": [{"urls": pool_urls}]}},
                "engines": {"e": engine},
                "routes": [],
            }
        )


def test_a_refused_proxy_url_is_named_without_its_credentials() -> None:
    with pytest.raises(ValueError, match="'ftp://proxy.example:21' is not") as error:
        check_proxy_url("ftp://user:secret@proxy.example:21")
    assert "secret" not in str(error.value)


def test_pool_username_is_encoded_whole_and_the_password_may_be_missing() -> None:
    # An unencoded "/" would end the URL's authority inside the login.
    assert (
        with_credentials("http://proxy.example:8080", "team/alice", None)
        == "http://team%2Falice:@proxy.example:8080"
    )


def test_env_substitution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VPN_USER", "alice")
    monkeypatch.setenv("VPN_PASS", "p@ss")
    path = tmp_path / "kakuremino.yaml"
    path.write_text("""
proxy_pools:
  vpn:
    sources:
      - urls: ["socks5h://${VPN_USER}:${VPN_PASS}@vpn.example:1080"]
engines:
  pooled: { type: curl_cffi, proxy_pool: vpn }
  literal: { type: curl_cffi, ja3: null, proxy: "http://$${NOT_A_VAR}.example:3128" }
routes:
  - hosts: ["*"]
    chain: [pooled]
""")
    config = load_config(path)

    assert config.proxy_pools["vpn"].urls() == ["socks5h://alice:p@ss@vpn.example:1080"]
    literal = config.engines["literal"]
    assert isinstance(literal, CurlCffiEngineConfig)
    assert literal.proxy == "http://${NOT_A_VAR}.example:3128"


def test_env_substitution_unset_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VPN_PASS", raising=False)
    path = tmp_path / "kakuremino.toml"
    path.write_text(
        '[engines.e]\ntype = "curl_cffi"\nproxy = "socks5h://u:${VPN_PASS}@h:1080"\n'
    )

    with pytest.raises(ValueError, match="VPN_PASS is not set"):
        load_config(path)
