import asyncio
import logging
import socket

import pytest

from kakuremino.config import Config, LimitsConfig
from kakuremino.core import safety
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import Router
from kakuremino.core.safety import (
    TargetNotAllowed,
    TargetUnresolvable,
    check_target,
    normalize_url,
)

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "http://localhost/",
        # IPv6 forms that carry a private IPv4 address: NAT64, SIIT, IPv4-compatible.
        "http://[64:ff9b::7f00:1]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[::ffff:0:a00:1]/",
        "http://[::127.0.0.1]/",
    ],
)
async def test_private_targets_refused(url: str) -> None:
    with pytest.raises(TargetNotAllowed):
        await check_target(url, allow_private=False)


@pytest.mark.parametrize("url", ["ftp://example.com/", "file:///etc/passwd"])
async def test_other_schemes_refused(url: str) -> None:
    with pytest.raises(TargetNotAllowed, match="is not allowed"):
        await check_target(url, allow_private=True)


@pytest.mark.parametrize(
    "url", ["http://x:99999/", "http://[127.0.0.1]/", "http:///", "http://exa mple/"]
)
async def test_invalid_urls_refused(url: str) -> None:
    with pytest.raises(TargetNotAllowed, match="not a valid URL"):
        await check_target(url, allow_private=True)


@pytest.mark.parametrize(
    ("url", "host"),
    [
        # Decoded, lower-cased and in punycode, as curl reads them: the check sees the name used.
        ("http://%61.example/", "a.example"),
        (
            "http://\u00df.example/",
            "xn--zca.example",
        ),  # Not "ss.example", as IDNA 2003 has it.
        ("http://\u24d0.example/", "a.example"),  # A circled "a".
        ("http://EXAMPLE.com/", "example.com"),
        ("http://[::1]:8080/", "::1"),
    ],
)
async def test_host_is_checked_as_curl_reads_it(url: str, host: str) -> None:
    target = await check_target(url, allow_private=True)
    assert target.host == host


async def test_normalized_url_is_what_gets_checked() -> None:
    assert normalize_url("http://%61.Example:80/a b") == "http://a.example/a%20b"


async def test_nat64_address_of_a_public_ipv4_is_public() -> None:
    target = await check_target("http://[64:ff9b::101:101]/", allow_private=False)
    assert target.address == "64:ff9b::101:101"


async def test_public_address_is_pinned() -> None:
    target = await check_target("https://1.1.1.1/", allow_private=False)
    assert (target.host, target.port, target.address) == ("1.1.1.1", 443, "1.1.1.1")


async def test_allow_private_skips_check() -> None:
    target = await check_target("http://127.0.0.1:8080/", allow_private=True)
    assert (target.host, target.port, target.address) == ("127.0.0.1", 8080, None)


async def test_slow_dns_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never_answers(host: str, port: int) -> list[tuple[object, ...]]:
        await asyncio.sleep(10)
        return []

    monkeypatch.setattr(safety, "_resolve", never_answers)
    token = safety.dns_timeout.set(0.05)
    try:
        with pytest.raises(TargetUnresolvable, match="no answer within 0.05 s"):
            await check_target("https://slow.example/", allow_private=False)
    finally:
        safety.dns_timeout.reset(token)


async def test_router_applies_the_configured_dns_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never_answers(host: str, port: int) -> list[tuple[object, ...]]:
        await asyncio.sleep(10)
        return []

    monkeypatch.setattr(safety, "_resolve", never_answers)
    router = Router(Config(limits=LimitsConfig(dns_timeout_seconds=1)))

    with pytest.raises(TargetUnresolvable, match="no answer within 1 s"):
        await router.fetch(
            FetchRequest.model_validate({"url": "https://slow.example/"})
        )
    # Only for that fetch: afterwards (and for other routers) the default holds again.
    assert safety.dns_timeout.get() == safety.DNS_TIMEOUT_SECONDS


async def test_a_public_ipv6_address_is_allowed() -> None:
    target = await check_target("http://[2606:4700:4700::1111]/", allow_private=False)
    assert target.address == "2606:4700:4700::1111"


def test_a_link_local_address_with_a_zone_id_is_not_public() -> None:
    # getaddrinfo answers link-local IPv6 addresses with their interface: fe80::1%eth0.
    assert not safety._is_public("fe80::1%eth0")


async def test_a_refused_address_is_logged_but_not_told(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolve(host: str, port: int) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))]

    monkeypatch.setattr(safety, "_resolve", resolve)
    with caplog.at_level(logging.INFO), pytest.raises(TargetNotAllowed) as error:
        await check_target("http://internal.example/", allow_private=False)

    # Callers mustn't learn internal addresses; the operator's log keeps them.
    [record] = [r for r in caplog.records if r.message == "target refused"]
    assert record.fields == {  # type: ignore[attr-defined]
        "host": "internal.example",
        "address": "10.0.0.7",
        "reason": "non-public address",
    }
    assert str(error.value) == "internal.example resolves to a non-public address"
