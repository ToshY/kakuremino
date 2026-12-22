"""A pool orders its proxies per request (rotation) and benches the ones that fail themselves (down,
or refusing the login), so later requests skip them for a while.
"""

import logging
import random
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypedDict
from urllib.parse import quote, urlsplit, urlunsplit

from curl_cffi import CurlOpt
from curl_cffi import requests as curl_requests
from curl_cffi.requests.exceptions import RequestException

from kakuremino.core.engine import ProxyProblem
from kakuremino.core.safety import is_public_address
from kakuremino.log import fields

PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks5", "socks5h"})

Rotation = Literal["random", "round_robin", "sticky"]
RefusalScope = Literal["proxy", "pool"]

BENCH_START_SECONDS = 5 * 60
BENCH_MAX_SECONDS = 6 * 3600
POOL_BENCH_SECONDS = 15 * 60
MAX_LIST_BYTES = 1024 * 1024
MAX_LIST_PROXIES = 10_000

logger = logging.getLogger(__name__)


def check_proxy_url(url: str) -> str:
    """Errors never show the URL's credentials."""
    parts = urlsplit(url)
    try:
        _ = parts.port  # Raises for a port that isn't a number in range.
    except ValueError:
        raise ValueError(
            "a proxy URL's port must be a number from 1 to 65535"
        ) from None
    if parts.scheme not in PROXY_SCHEMES or not parts.hostname:
        raise ValueError(
            f"{proxy_label(url)!r} is not a proxy URL: use "
            f"{', '.join(sorted(PROXY_SCHEMES))} with a host"
        )
    return url


def proxy_label(url: str) -> str:
    """Without credentials: safe to log and show."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")


@dataclass(frozen=True)
class Proxy:
    url: str
    # The hostname a `dns` source resolved to this proxy.
    origin: str | None = None

    @property
    def label(self) -> str:
        if self.origin is None:
            return proxy_label(self.url)
        parts = urlsplit(self.url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{self.origin}{port} ({parts.hostname})"


def with_credentials(url: str, username: str | None, password: str | None) -> str:
    parts = urlsplit(url)
    if username is None or parts.username is not None:
        return url
    userinfo = f"{quote(username, safe='')}:{quote(password or '', safe='')}"
    return urlunsplit(parts._replace(netloc=f"{userinfo}@{parts.netloc}"))


class RefreshingSource(Protocol):
    proxies: list[Proxy]
    refresh_minutes: int

    def refresh(self) -> None:
        """Update `proxies` (blocking); keep them when the update fails."""


MAX_NORDVPN_BYTES = 16 * 1024 * 1024
# NordVPN's server names (se123, socks-us12): a hostname goes in a URL with the service credentials,
# so one that could point anywhere else is skipped.
NORDVPN_HOSTNAME = re.compile(r"[a-z0-9-]+\.nordvpn\.com")
# Only the fields Kakuremino reads: the HTTPS list is ~0.7 MB this way instead of ~25 MB.
NORDVPN_API = (
    "https://api.nordvpn.com/v1/servers"
    "?filters[servers_technologies][identifier]={technology}&limit=0"
    "&fields[servers.hostname]&fields[servers.load]&fields[servers.status]"
    "&fields[servers.locations.country.code]"
)
NORDVPN_TECHNOLOGY = {"socks5": "socks", "https": "proxy_ssl"}
NORDVPN_SOCKS_PORT = 1080
NORDVPN_HTTPS_PORT = 89


class NordVpnProxySource:
    """From NordVPN's undocumented server list. An HTTPS proxy's certificate is for
    *.proxy.nordvpn.com, so server uk871.nordvpn.com is used as https://uk871.proxy.nordvpn.com:89.
    """

    def __init__(
        self,
        username: str | None,
        password: str | None,
        countries: list[str],
        max_load: int,
        refresh_minutes: int,
        protocol: str = "socks5",
    ):
        self.username = username
        self.password = password
        self.countries = set(countries)
        self.max_load = max_load
        self.refresh_minutes = refresh_minutes
        self.protocol = protocol
        self.proxies: list[Proxy] = []

    def refresh(self) -> None:
        try:
            servers = _fetch_nordvpn_servers(NORDVPN_TECHNOLOGY[self.protocol])
        except (RequestException, ValueError) as e:  # ValueError: not JSON
            logger.warning(
                "NordVPN server list not fetched; keeping the previous proxies",
                extra=fields(kept=len(self.proxies), error=str(e)),
            )
            return

        online = sorted((load, hostname) for hostname, load in self._usable(servers))
        # All of them when none is at or below max_load.
        chosen = [h for load, h in online if load <= self.max_load] or [
            h for _, h in online
        ]
        if not chosen:
            # An answer without usable servers (broken, or none in these countries) mustn't empty the
            # pool, as a list source that reads no proxies keeps its previous ones.
            logger.warning(
                "NordVPN server list has no usable servers; keeping the previous proxies",
                extra=fields(kept=len(self.proxies), countries=sorted(self.countries)),
            )
            return
        self.proxies = [
            Proxy(with_credentials(self._proxy_url(h), self.username, self.password))
            for h in chosen
        ]
        logger.info(
            "NordVPN servers loaded",
            extra=fields(
                protocol=self.protocol,
                servers=len(online),
                proxies=len(self.proxies),
                countries=sorted(self.countries),
            ),
        )

    def _proxy_url(self, hostname: str) -> str:
        if self.protocol == "socks5":
            return f"socks5h://{hostname}:{NORDVPN_SOCKS_PORT}"
        # _usable lets only <name>.nordvpn.com through, without dots in the name.
        name = hostname.removesuffix(".nordvpn.com")
        return f"https://{name}.proxy.nordvpn.com:{NORDVPN_HTTPS_PORT}"

    def _usable(self, servers: Any) -> list[tuple[str, int]]:
        """Entries in an unexpected shape are skipped: the API is undocumented."""
        usable = []
        for server in servers if isinstance(servers, list) else []:
            try:
                hostname = server["hostname"]
                load = int(server["load"])
                country = server["locations"][0]["country"]["code"]
                online = server["status"] == "online"
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if not online or not isinstance(hostname, str):
                continue
            if not NORDVPN_HOSTNAME.fullmatch(hostname):
                continue
            if self.countries and country not in self.countries:
                continue
            usable.append((hostname, load))
        return usable


class DnsProxySource:
    """One proxy per IP address behind a proxy URL's hostname (a provider's many servers behind one name)."""

    LOOKUPS = (
        3  # DNS round robin may answer with a subset; a few lookups catch more of them.
    )

    def __init__(self, url: str, refresh_minutes: int, ipv6: bool):
        self.url = url
        self.refresh_minutes = refresh_minutes
        self.ipv6 = ipv6
        parts = urlsplit(url)
        self.host = parts.hostname or ""
        self.port = parts.port
        self.proxies: list[Proxy] = []
        self._last_found: set[str] = set()

    def refresh(self) -> None:
        found: set[str] = set()
        error: str | None = None
        for _ in range(self.LOOKUPS):
            try:
                infos = _getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
            except OSError as e:
                error = str(e)
                continue
            for family, *_, address in infos:
                if family == socket.AF_INET or (
                    self.ipv6 and family == socket.AF_INET6
                ):
                    found.add(str(address[0]))
        if not found:
            logger.warning(
                "proxy hostname not resolved; keeping the previous proxies",
                extra=fields(host=self.host, kept=len(self.proxies), error=error),
            )
            return
        # Addresses from the previous refresh stay one more cycle, so a partial answer doesn't
        # shrink the pool at once.
        addresses = sorted(found | self._last_found)
        self._last_found = found
        self.proxies = [Proxy(self._url_for(ip), origin=self.host) for ip in addresses]
        logger.info(
            "proxy hostname resolved",
            extra=fields(host=self.host, proxies=len(self.proxies)),
        )

    def _url_for(self, ip: str) -> str:
        parts = urlsplit(self.url)
        userinfo, _, _ = parts.netloc.rpartition("@")
        host = f"[{ip}]" if ":" in ip else ip
        port = f":{parts.port}" if parts.port else ""
        netloc = f"{userinfo}@{host}{port}" if userinfo else f"{host}{port}"
        return urlunsplit(parts._replace(netloc=netloc))


class ListProxySource:
    """Whoever edits the list mustn't get the pool's credentials or reach the internal network: the
    credentials go only to `host:port` lines, and proxies resolving to a non-public address are
    skipped unless `allow_private`. Lines that aren't proxies are counted, never logged (they can
    hold credentials); a download link is logged by scheme and host only (it can hold a token).
    """

    def __init__(
        self,
        location: str,
        scheme: str,
        username: str | None,
        password: str | None,
        refresh_minutes: int,
        *,
        allow_private: bool,
    ):
        self.location = location
        self.allow_private = allow_private
        self.scheme = scheme
        self.username = username
        self.password = password
        self.refresh_minutes = refresh_minutes
        self.proxies: list[Proxy] = []

    @property
    def label(self) -> str:
        if self.location.startswith("/"):
            return self.location
        parts = urlsplit(self.location)
        return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"

    def refresh(self) -> None:
        try:
            text = _read_proxy_list(self.location)
        except (OSError, RequestException, ValueError) as e:
            logger.warning(
                "proxy list not read; keeping the previous proxies",
                extra=fields(
                    list=self.label,
                    kept=len(self.proxies),
                    error=str(e).replace(self.location, self.label),
                ),
            )
            return
        urls, skipped = parse_proxy_list(
            text, self.scheme, self.username, self.password
        )
        if not self.allow_private:
            public = [url for url in urls if _has_public_host(url)]
            skipped += len(urls) - len(public)
            urls = public
        if not urls:
            logger.warning(
                "proxy list has no proxies; keeping the previous ones",
                extra=fields(list=self.label, kept=len(self.proxies), skipped=skipped),
            )
            return
        self.proxies = [Proxy(url) for url in urls]
        logger.info(
            "proxy list loaded",
            extra=fields(list=self.label, proxies=len(self.proxies), skipped=skipped),
        )


def parse_proxy_list(
    text: str, scheme: str, username: str | None = None, password: str | None = None
) -> tuple[list[str], int]:
    """The proxy URLs and the number of lines skipped; the pool's `username` and `password` go to
    `host:port` lines only."""
    urls: dict[str, None] = {}  # Ordered, without duplicates.
    skipped = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        url = _list_entry(line, scheme, username, password)
        if url is None:
            skipped += 1
        elif len(urls) < MAX_LIST_PROXIES:
            urls[url] = None
    return list(urls), skipped


def _list_entry(
    line: str, scheme: str, username: str | None, password: str | None
) -> str | None:
    if "://" in line:
        try:
            return check_proxy_url(line)
        except ValueError:
            return None
    parts = line.split(":")
    if len(parts) not in (2, 4):
        return None
    host, port = parts[0], parts[1]
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    url = f"{scheme}://{host}:{port}"
    if len(parts) == 4:
        return with_credentials(url, parts[2], parts[3])
    return with_credentials(url, username, password)


@dataclass
class ProxyHealth:
    failures: int = 0  # Consecutive proxy failures; sets the next bench length.
    benched_until: float = 0.0  # time.monotonic() value; 0 = not benched.
    last_error: str | None = None


class ProxyState(TypedDict):
    proxy: str
    state: Literal["ok", "benched"]
    benched_seconds: int
    failures: int
    last_error: str | None


class PoolState(TypedDict):
    rotation: Rotation
    refusal_scope: RefusalScope
    pool_benched_seconds: int
    sticky_hosts: int
    proxies: list[ProxyState]


@dataclass
class StickyAssignment:
    proxy: Proxy
    until: float


@dataclass
class ProxyPool:
    name: str
    proxies: list[Proxy]  # Fixed ones (`urls` sources).
    rotation: Rotation = "random"
    sticky_minutes: int = 30
    refusal_scope: RefusalScope = "proxy"
    health: dict[Proxy, ProxyHealth] = field(default_factory=dict)
    sticky: dict[str, StickyAssignment] = field(default_factory=dict)
    pool_benched_until: float = 0.0
    _next: int = field(default=0, init=False, repr=False)
    # `dns`, `list` and `nordvpn` sources, refreshed in the background.
    refreshing: list["RefreshingSource"] = field(default_factory=list)

    def current(self) -> list[Proxy]:
        return self.proxies + [p for source in self.refreshing for p in source.proxies]

    def candidates(self, host: str) -> list[Proxy]:
        """Best first, benched ones left out; if every proxy is benched, the one whose bench ends
        soonest is still tried, alone, rather than failing without trying."""
        now = _now()
        proxies = self.current()
        available = [p for p in proxies if not self._benched(p, now)]
        if not available:
            return [min(proxies, key=lambda p: self._bench_end(p))] if proxies else []

        match self.rotation:
            case "round_robin":
                start = self._next % len(proxies)
                self._next += 1
                ordered = proxies[start:] + proxies[:start]
                usable = set(available)
                return [p for p in ordered if p in usable]
            case "sticky":
                self._forget_expired_sticky(now)
                assigned = self.sticky.get(host)
                rest = random.sample(available, len(available))
                if assigned and assigned.proxy in available:
                    rest.remove(assigned.proxy)
                    return [assigned.proxy, *rest]
                return rest
            case _:
                return random.sample(available, len(available))

    def report_success(self, proxy: Proxy, host: str) -> None:
        now = _now()
        health = self.health.setdefault(proxy, ProxyHealth())
        if health.failures:
            logger.info(
                "proxy works again",
                extra=fields(
                    pool=self.name, proxy=proxy.label, failures=health.failures
                ),
            )
        health.failures = 0
        health.benched_until = 0.0
        if self.rotation == "sticky":
            self.sticky[host] = StickyAssignment(proxy, now + self.sticky_minutes * 60)

    def report_failure(self, proxy: Proxy, problem: ProxyProblem, error: str) -> None:
        """Only for failures of the proxy itself."""
        now = _now()
        health = self.health.setdefault(proxy, ProxyHealth())
        health.last_error = error
        if problem == "refused" and self.refusal_scope == "pool":
            self.pool_benched_until = now + POOL_BENCH_SECONDS
            logger.warning(
                "proxy refused the login; benching the whole pool",
                extra=fields(
                    pool=self.name,
                    proxy=proxy.label,
                    seconds=POOL_BENCH_SECONDS,
                    error=error,
                ),
            )
            return

        health.failures += 1
        seconds = min(
            BENCH_START_SECONDS * 2 ** (health.failures - 1), BENCH_MAX_SECONDS
        )
        health.benched_until = now + seconds
        logger.warning(
            "proxy benched",
            extra=fields(
                pool=self.name,
                proxy=proxy.label,
                problem=problem,
                failures=health.failures,
                seconds=seconds,
                error=error,
            ),
        )

    def status(self) -> "PoolState":
        """For GET /api/v1/proxies: no credentials, only labels."""
        now = _now()
        self._forget_expired_sticky(now)
        return {
            "rotation": self.rotation,
            "refusal_scope": self.refusal_scope,
            "pool_benched_seconds": _seconds_left(self.pool_benched_until, now),
            "sticky_hosts": len(self.sticky),
            "proxies": [
                {
                    "proxy": proxy.label,
                    "state": "benched" if self._benched(proxy, now) else "ok",
                    "benched_seconds": _seconds_left(self._bench_end(proxy), now),
                    "failures": self.health.get(proxy, ProxyHealth()).failures,
                    "last_error": self.health.get(proxy, ProxyHealth()).last_error,
                }
                for proxy in self.current()
            ],
        }

    def is_benched(self, proxy: Proxy) -> bool:
        return self._benched(proxy, _now())

    def _bench_end(self, proxy: Proxy) -> float:
        own = self.health.get(proxy, ProxyHealth()).benched_until
        return max(own, self.pool_benched_until)

    def _benched(self, proxy: Proxy, now: float) -> bool:
        return self._bench_end(proxy) > now

    def _forget_expired_sticky(self, now: float) -> None:
        for host in [h for h, a in self.sticky.items() if a.until <= now]:
            del self.sticky[host]


def _fetch_nordvpn_servers(technology: str) -> Any:
    # Seam: tests replace it with recorded data.
    with curl_requests.Session() as session:
        session.curl_options[CurlOpt.MAXFILESIZE_LARGE] = MAX_NORDVPN_BYTES
        response = session.get(NORDVPN_API.format(technology=technology), timeout=30)
    if response.status_code != 200:
        raise ValueError(f"NordVPN server list: HTTP {response.status_code}")
    return response.json()


def _read_proxy_list(location: str) -> str:
    if location.startswith("/"):
        with open(location, "rb") as file:
            data = file.read(MAX_LIST_BYTES + 1)
        if len(data) > MAX_LIST_BYTES:
            raise ValueError(f"the list is over {MAX_LIST_BYTES // 1024} KB")
    else:
        with curl_requests.Session() as session:
            session.curl_options[CurlOpt.MAXFILESIZE_LARGE] = MAX_LIST_BYTES
            response = session.get(location, timeout=30)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        data = response.content
    return data.decode("utf-8", errors="replace")


def _has_public_host(url: str) -> bool:
    """Blocking; False when the host doesn't resolve."""
    try:
        infos = _getaddrinfo(urlsplit(url).hostname, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False
    return bool(infos) and all(is_public_address(str(info[4][0])) for info in infos)


def _getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
    # Seam: tests replace it with a fake resolver.
    return socket.getaddrinfo(*args, **kwargs)


def _now() -> float:
    # Seam: tests replace the clock.
    return time.monotonic()


def _seconds_left(until: float, now: float) -> int:
    return max(0, round(until - now))
