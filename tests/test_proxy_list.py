import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from kakuremino.config import load_config
from kakuremino.core import proxy_pool as pool_module
from kakuremino.core.models import FetchRequest
from kakuremino.core.proxy_pool import ListProxySource, parse_proxy_list
from kakuremino.core.router import Router
from tests.test_proxy_dns import pool_config, resolve

pytestmark = pytest.mark.anyio


def labels(source: ListProxySource) -> list[str]:
    return [proxy.url for proxy in source.proxies]


def test_parse_formats() -> None:
    text = """
        # a comment
        198.51.100.1:8080
        198.51.100.2:3128:user:p@ss
        socks5h://203.0.113.7:1080
        198.51.100.1:8080
        host-without-port
        198.51.100.3:99999
        198.51.100.3:0
        198.51.100.4:80:only-user
        ftp://198.51.100.5:21
        http://198.51.100.6:port
    """

    urls, skipped = parse_proxy_list(text, "socks5")

    assert urls == [
        "socks5://198.51.100.1:8080",
        "socks5://user:p%40ss@198.51.100.2:3128",
        "socks5h://203.0.113.7:1080",
    ]
    assert skipped == 6


def test_parse_caps_the_number_of_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_module, "MAX_LIST_PROXIES", 2)

    urls, _ = parse_proxy_list("a:1\nb:2\nc:3\n", "http")

    assert urls == ["http://a:1", "http://b:2"]


def test_file_is_read_again_on_refresh(tmp_path: Path) -> None:
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("198.51.100.1:8080\nhttp://own:pw@198.51.100.2:8080\n")
    source = ListProxySource(
        str(proxies), "http", "pool", "secret", 60, allow_private=True
    )

    source.refresh()
    assert labels(source) == [
        "http://pool:secret@198.51.100.1:8080",  # the pool's credentials
        "http://own:pw@198.51.100.2:8080",  # its own
    ]

    proxies.write_text("198.51.100.3:8080\n")
    source.refresh()
    assert labels(source) == ["http://pool:secret@198.51.100.3:8080"]


def test_pool_credentials_only_go_to_host_port_lines(tmp_path: Path) -> None:
    # Whoever edits the list chooses the hosts: a full URL there must not get the pool's login.
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("198.51.100.1:8080\nhttp://attacker.example:3128\n")
    source = ListProxySource(
        str(proxies), "http", "pool", "secret", 60, allow_private=True
    )

    source.refresh()
    assert labels(source) == [
        "http://pool:secret@198.51.100.1:8080",
        "http://attacker.example:3128",
    ]


def test_proxies_on_non_public_addresses_are_skipped(tmp_path: Path) -> None:
    # Whoever edits the list mustn't point API callers' requests into the internal network.
    proxies = tmp_path / "proxies.txt"
    proxies.write_text(
        "1.1.1.1:8080\n127.0.0.1:1080\n10.0.0.5:3128\nsocks5://[::1]:1080\n"
    )
    source = ListProxySource(str(proxies), "http", None, None, 60, allow_private=False)

    source.refresh()
    assert labels(source) == ["http://1.1.1.1:8080"]


def test_proxies_whose_host_does_not_resolve_are_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve(monkeypatch, ["1.1.1.1"])  # The second lookup fails.
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("public.example:8080\nunknown.example:8080\n")
    source = ListProxySource(str(proxies), "http", None, None, 60, allow_private=False)

    source.refresh()
    assert labels(source) == ["http://public.example:8080"]


def test_a_list_over_plain_http_is_refused_with_pool_credentials() -> None:
    with pytest.raises(ValidationError, match="https:// URL or a file"):
        pool_config(
            {
                "username": "pool",
                "password": "secret",
                "sources": [{"list": "http://lists.example/proxies.txt"}],
            }
        )
    # Over https, from a file, or without the pool's credentials, it's fine.
    for location in ("https://lists.example/proxies.txt", "/config/proxies.txt"):
        pool_config(
            {"username": "pool", "password": "secret", "sources": [{"list": location}]}
        )
    pool_config({"sources": [{"list": "http://lists.example/proxies.txt"}]})


@pytest.mark.parametrize("problem", ["missing", "empty", "too-big"])
def test_failed_refresh_keeps_the_proxies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("198.51.100.1:8080\n")
    source = ListProxySource(str(proxies), "http", None, None, 60, allow_private=True)
    source.refresh()

    if problem == "missing":
        proxies.unlink()
    elif problem == "empty":
        proxies.write_text("# nothing here\n")
    else:
        monkeypatch.setattr(pool_module, "MAX_LIST_BYTES", 10)
        proxies.write_text("198.51.100.2:8080\n")
    source.refresh()

    assert labels(source) == ["http://198.51.100.1:8080"]


def test_download(site: str) -> None:
    source = ListProxySource(
        f"{site}/proxy-list", "http", None, None, 60, allow_private=True
    )

    source.refresh()

    assert labels(source) == [
        "http://198.51.100.1:8080",
        "http://alice:s3cret@198.51.100.2:8080",
        "socks5h://bob:pw@203.0.113.7:1080",
    ]


@pytest.mark.parametrize(
    "path", ["/missing-token-abc", "/big-unsized/2000000"], ids=["404", "too-big"]
)
def test_failed_download_logs_no_path(
    site: str, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    source = ListProxySource(
        f"{site}{path}", "http", None, None, 60, allow_private=True
    )

    with caplog.at_level(logging.WARNING):
        source.refresh()

    assert source.proxies == []
    [record] = [r for r in caplog.records if r.getMessage().startswith("proxy list")]
    logged = str(record.fields)  # type: ignore[attr-defined]
    assert f"'list': '{site}'" in logged
    # A download link's path can hold a token.
    assert path.split("/")[1] not in logged


async def test_fetch_through_a_listed_proxy(site: str, tmp_path: Path) -> None:
    # The fake site also answers as a forward proxy.
    proxies = tmp_path / "proxies.txt"
    proxies.write_text(site.removeprefix("http://") + "\n")
    router = Router(pool_config({"sources": [{"list": str(proxies)}]}))

    result = await router.fetch(
        FetchRequest.model_validate({"url": "http://example.com/page"})
    )

    assert result.response.body.startswith(b"via proxy: http://example.com/page")


@pytest.mark.parametrize(
    "source", [{"list": "proxies.txt"}, {"list": "file:///x"}, {"list": "ftp://x/y"}]
)
def test_list_needs_a_url_or_an_absolute_path(source: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="absolute file path"):
        pool_config({"sources": [source]})


def test_flaresolverr_refuses_a_list_source() -> None:
    with pytest.raises(ValidationError, match="has a list source"):
        pool_config(
            {"sources": [{"list": "/config/proxies.txt"}]},
            {"type": "flaresolverr", "url": "http://solver:8191", "proxy_pool": "vpn"},
        )


def test_list_source_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxies = tmp_path / "proxies.txt"
    proxies.write_text("198.51.100.1:1080\n")
    monkeypatch.setenv("KAKUREMINO_PROXY_POOLS__SHOP__SOURCES__0__LIST", str(proxies))
    monkeypatch.setenv("KAKUREMINO_PROXY_POOLS__SHOP__SOURCES__0__SCHEME", "socks5")
    # 198.51.100.0/24 is a documentation range, not public: allowed only with private targets.
    monkeypatch.setenv("KAKUREMINO_ALLOW_PRIVATE_TARGETS", "true")

    config = load_config()
    router = Router(config)

    assert [p.url for p in router.pools["shop"].current()] == [
        "socks5://198.51.100.1:1080"
    ]


def test_dns_with_several_hostnames(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve(monkeypatch, *[["192.0.2.1"]] * 3, *[["192.0.2.2", "192.0.2.3"]] * 3)
    config = pool_config(
        {"sources": [{"dns": ["socks5://a.example:1080", "socks5://b.example:1080"]}]}
    )

    pool = Router(config).pools["vpn"]

    assert [p.label for p in pool.current()] == [
        "socks5://a.example:1080 (192.0.2.1)",
        "socks5://b.example:1080 (192.0.2.2)",
        "socks5://b.example:1080 (192.0.2.3)",
    ]


def test_dns_needs_a_hostname() -> None:
    with pytest.raises(ValidationError, match="at least one proxy URL"):
        pool_config({"sources": [{"dns": []}]})
