"""Refuse targets that would turn the proxy into a way into private networks (SSRF)."""

import asyncio
import ipaddress
import logging
import socket
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pydantic import AnyHttpUrl, TypeAdapter, ValidationError

from kakuremino.log import fields

logger = logging.getLogger(__name__)

# A slow DNS server shouldn't hold a request (and a resolver thread) for long. The default: the router
# sets `limits.dns_timeout_seconds` for each fetch.
DNS_TIMEOUT_SECONDS = 10.0
dns_timeout: ContextVar[float] = ContextVar("dns_timeout", default=DNS_TIMEOUT_SECONDS)

# The WHATWG URL parser (as browsers and pydantic's HttpUrl use): it decodes and lower-cases the host and
# converts international names to punycode, the way curl does too.
_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)

# IPv6 prefixes that carry an IPv4 address a gateway may connect to: NAT64 (64:ff9b::/96), SIIT
# (::ffff:0:0:0/96) and the deprecated IPv4-compatible form (::/96).
EMBEDDED_IPV4 = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("::ffff:0:0:0/96"),
    ipaddress.IPv6Network("::/96"),
)


class TargetNotAllowed(Exception):
    """The target URL is not allowed; no engine should try it."""


class TargetUnresolvable(Exception):
    """The target host could not be resolved."""


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    # Address the connection must be pinned to, so DNS can't change between check and use.
    # None when private targets are allowed (no check, no pinning).
    address: str | None


def normalize_url(url: str) -> str:
    """`url` as the WHATWG URL parser writes it; part of the plugin API.

    Connect to this string, not to the URL as received: a host such as `%61.example` or `ß.example` is
    read differently by different parsers, and the check must see the name the connection uses.
    Raises `TargetNotAllowed` for anything but a valid http(s) URL.
    """
    scheme = url.partition(":")[0].lower()
    if scheme not in ("http", "https"):
        raise TargetNotAllowed(f"scheme {scheme!r} is not allowed")
    try:
        return str(_URL.validate_python(url))
    except ValidationError as e:
        raise TargetNotAllowed("not a valid URL") from e


async def check_target(url: str, allow_private: bool) -> Target:
    """Check `url` before connecting to it; part of the plugin API.

    Engines call this before every connection, including each redirect they follow themselves.
    Raises `TargetNotAllowed` (not a valid http(s) URL, or a non-public address unless
    `allow_private`) or `TargetUnresolvable` (DNS failed or took longer than the configured timeout).
    The host is checked as `normalize_url` writes it: connect to that URL, and to the returned
    `address` when it's set, so neither the name nor DNS can change between check and use.
    """
    parsed = _URL.validate_python(normalize_url(url))
    # An http(s) URL always has a host, and pydantic fills in the scheme's default port.
    assert parsed.host is not None and parsed.port is not None
    host = parsed.host.strip("[]")  # An IPv6 host comes in brackets.
    port = parsed.port
    if allow_private:
        return Target(host, port, None)

    timeout = dns_timeout.get()
    try:
        async with asyncio.timeout(timeout):
            infos = await _resolve(host, port)
    except socket.gaierror as e:
        raise TargetUnresolvable(f"cannot resolve {host}: {e.strerror}") from e
    except TimeoutError as e:
        raise TargetUnresolvable(
            f"cannot resolve {host}: no answer within {timeout:g} s"
        ) from e

    addresses = [str(info[4][0]) for info in infos]
    for address in addresses:
        if not _is_public(address):
            # The address stays in the log: telling callers would let them map internal DNS.
            logger.info(
                "target refused",
                extra=fields(host=host, address=address, reason="non-public address"),
            )
            raise TargetNotAllowed(f"{host} resolves to a non-public address")
    return Target(host, port, addresses[0])


async def _resolve(host: str, port: int) -> list[tuple[Any, ...]]:
    # Seam: tests replace the resolver.
    return list(
        await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    )


def is_public_address(address: str) -> bool:
    """Whether `address` (an IP address) is public, as the target check judges it."""
    return _is_public(address)


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)  # Zone IDs (fe80::1%eth0) parse too.
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in EMBEDDED_IPV4):
            # The last 32 bits are the IPv4 address a NAT64 gateway (or the like) would reach.
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast
